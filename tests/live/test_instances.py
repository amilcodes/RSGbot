"""Practice instances side by side (no game, no OS input): instance selection, the lean settings
profile and its calibration, the memory guard, status / estimate, per-instance heartbeats and the
instance maker."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rsg.core.client_options import clients_using, merge_options, parse_options, profile_options
from rsg.core.config import CLIENT_PROFILE_PRESETS, RENDER_COST_FIELDS, ClientSettingsProfile, Settings
from rsg.practice import instances as I
from rsg.practice.config import PORT_ENV, PracticeClientConfig

TOKEN = "cd" * 32


def write_instance(root: Path, n: int, *, oracle: int | None = None, frame: int | None = None, profile: str | None = "practice", world: str = "New World") -> Path:
    gd = I.game_dir_for(n, base=root)
    (gd / "config").mkdir(parents=True)
    o, f = I.ports_for(n)
    cfg = {"schema": "rsg-practice/config@1", "dev_mode": True, "oracle": {"enabled": True, "port": oracle or o, "token": TOKEN},
           "frame_export": {"enabled": True, **({"port": frame} if frame else {})}, "remote_input": {"enabled": True}, "autoload_world": world}
    (gd / "config" / "rsg-practice.json").write_text(json.dumps(cfg))
    if profile:
        (gd / "options.txt").write_text(merge_options("maxFps:60\n", ClientSettingsProfile.preset(profile)))
    return gd


# -- selection ---------------------------------------------------------------------------------------------------


def test_resolve_instance_from_number_dir_or_env(tmp_path):
    assert I.resolve_instance(None, None, {}, base=tmp_path) == I.PracticeInstance(1, tmp_path / "minecraft-rsg-practice")
    assert I.resolve_instance(2, None, {}, base=tmp_path).game_dir == tmp_path / "minecraft-rsg-practice-2"
    assert I.resolve_instance(None, tmp_path / "minecraft-rsg-practice-3", {}).n == 3
    assert I.resolve_instance(None, None, {"RSG_PRACTICE_GAME_DIR": str(tmp_path / "minecraft-rsg-practice-2")}).n == 2
    assert I.resolve_instance(None, tmp_path / "elsewhere", {}).n == 1
    with pytest.raises(I.InstanceError):
        I.resolve_instance(2, tmp_path / "minecraft-rsg-practice-3", {})
    with pytest.raises(I.InstanceError):
        I.game_dir_for(0)
    assert I.ports_for(1) == (47615, 47616) and I.ports_for(2) == (47625, 47626)


def test_client_config_dials_the_instance_port_not_instance_1(tmp_path, monkeypatch):
    """Regression: from_settings(None, game_dir=X) took the port only from the env / settings directory,
    so instance 2's client dialled 47615 (instance 1) with the same token."""
    gd = write_instance(tmp_path, 2)
    assert PracticeClientConfig.from_settings(None, env={}, game_dir=gd).port == 47625
    inst = I.resolve_instance(2, base=tmp_path)
    monkeypatch.setenv(PORT_ENV, "47615")  # a process-wide override must not send instance 2 to instance 1
    monkeypatch.delenv("RSG_PRACTICE_TOKEN", raising=False)
    cfg = inst.client_config()
    assert cfg.port == 47625 and cfg.game_dir == gd and cfg.resolve_token({}) == TOKEN
    monkeypatch.setenv("RSG_PRACTICE_FRAME_PORT", "47616")
    assert inst.frame_endpoint().port == 47626 and inst.oracle_port == 47625 and inst.frame_port == 47626
    gd3 = write_instance(tmp_path, 3, oracle=47635, frame=47640)
    assert I.PracticeInstance(3, gd3).frame_port == 47640
    assert "token" not in json.dumps(inst.describe()).replace("token_set", "")


def test_detect_profile_from_options(tmp_path):
    a = write_instance(tmp_path, 1, profile="practice")
    b = write_instance(tmp_path, 2, profile="practice_lean")
    c = write_instance(tmp_path, 3, profile=None)
    assert I.detect_profile(a) == "practice" and I.detect_profile(b) == "practice_lean" and I.detect_profile(c) is None
    o = parse_options((b / "options.txt").read_text())
    assert (o["renderDistance"], o["maxFps"], o["entityDistanceScaling"], o["particles"]) == ("8", "30", "1.0", "2")
    o["renderDistance"] = "10"
    assert I.detect_profile(b, o) is None


def test_heap_flags_keep_nothing_else_of_the_command_line():
    line = "java -Xms512M -Xmx1280M -XX:+UseG1GC -cp a.jar net.minecraft.client.main.Main --accessToken SECRETSECRET --gameDir /x"
    assert I.heap_flags(line) == {"xmx": "-Xmx1280M", "xms": "-Xms512M"}
    assert I.heap_mb("-Xmx2G") == 2048.0 and I.heap_mb("-Xmx1280M") == 1280.0 and I.heap_mb(None) is None

    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=line + "\n", stderr="")

    flags = I.java_heap_flags(42, run=run)
    assert flags == {"xmx": "-Xmx1280M", "xms": "-Xms512M"} and "SECRET" not in json.dumps(flags)


def test_process_probes_parse_lsof_ps_and_footprint():
    outs = {"lsof": "6893\n", "ps": "  724928\n", "footprint": "java [6893]: 64-bit\n    Footprint: 3755 MB (4096 bytes per page)\n"}

    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=outs[cmd[0]], stderr="")

    assert I.listening_pid(47615, run=run) == 6893
    assert I.rss_mb(6893, run=run) == 707.9
    assert I.phys_footprint_mb(6893, run=run) == 3755.0
    assert I.listening_pid(1, run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")) is None


# -- the lean profile -------------------------------------------------------------------------------------------


def test_lean_profile_changes_only_render_cost_and_keeps_old_keys():
    p, lean = CLIENT_PROFILE_PRESETS["practice"], CLIENT_PROFILE_PRESETS["practice_lean"]
    a, b = p.model_dump(), lean.model_dump()
    assert {k for k in a if a[k] != b[k]} == set(RENDER_COST_FIELDS)
    assert (lean.render_distance, lean.max_fps, lean.entity_distance_scaling, lean.particles) == (8, 30, 1.0, "minimal")
    assert (lean.fov_normal, lean.gamma, lean.gui_scale, lean.text_background_opacity, lean.graphics, lean.f3_open) == (p.fov_normal, p.gamma, p.gui_scale, p.text_background_opacity, p.graphics, p.f3_open)
    # adding max_fps did not change any existing calibration key (records on disk stay valid)
    assert p.calibration_key() == "20d403ea0070e87c"
    assert CLIENT_PROFILE_PRESETS["ruleset"].calibration_key() == "bd89b9a867e7cdd6"
    assert p.model_copy(update={"window_width": 1708, "window_height": 960, "gui_scale": 3}).calibration_key() != lean.calibration_key()
    assert lean.calibration_key() != p.calibration_key()
    assert profile_options(lean)["maxFps"] == "30" and "maxFps" not in profile_options(p)
    with pytest.raises(ValueError):
        p.render_sibling(gui_scale=2)


def test_live_env_profiles_set_their_render_keys(monkeypatch):
    from rsg.live.profile import live_env

    inherited = {"RSG__CLIENT__RENDER_DISTANCE": "8", "RSG__CLIENT__MAX_FPS": "30", "RSG__CLIENT__WINDOW_WIDTH": "1708"}
    lean = live_env(inherited, profile="practice_lean")
    assert lean["RSG__CLIENT__PARTICLES"] == "minimal" and lean["RSG__CLIENT__MAX_FPS"] == "30" and lean["RSG__CLIENT__WINDOW_WIDTH"] == "1708"
    prac = live_env(inherited, profile="practice")
    assert prac["RSG__CLIENT__RENDER_DISTANCE"] == "12" and "RSG__CLIENT__MAX_FPS" not in prac and prac["RSG__CLIENT__WINDOW_WIDTH"] == "1708"
    assert live_env({"RSG__CLIENT__RENDER_DISTANCE": "16"})["RSG__CLIENT__RENDER_DISTANCE"] == "16"  # no profile: legacy setdefault
    with pytest.raises(ValueError):
        live_env({}, profile="speedrun")
    s = Settings.load(None, env=lean)
    assert s.client.max_fps == 30 and s.client.render_distance == 8 and s.client.particles == "minimal"


def test_render_variant_reuses_practice_calibration(tmp_path):
    from rsg.bodies.pixel.aim import AimGain, AimGainStore
    from rsg.perception.calibration.store import CalibrationRecord, CalibrationStore
    from rsg.perception.hud.calibration import HudGuiCalibration, HudGuiCalibrationStore
    from rsg.runner.calibration_gate import calibration_status, derive_render_variant, render_siblings

    win = {"window_width": 1708, "window_height": 960, "gui_scale": 3, "gamma": 5.0, "fov_normal": 110, "render_distance": 12, "mouse_sensitivity": 0.5, "pause_on_lost_focus": False}
    prac = ClientSettingsProfile(**win)
    lean = prac.render_sibling(render_distance=8, max_fps=30, entity_distance_scaling=1.0, particles="minimal")
    s = Settings().model_copy(update={"paths": Settings().paths.model_copy(update={"calibration_dir": tmp_path / "cal"}), "client": lean})
    mid = "m-test"
    assert prac.calibration_key() in {x.calibration_key() for x in render_siblings(lean)}
    # nothing to copy yet
    assert derive_render_variant(s, mid) == []
    AimGainStore(tmp_path / "cal", mid).save(AimGain(counts_per_degree_yaw=6.67, counts_per_degree_pitch=6.67, source="calibrated", samples=6), prac)
    CalibrationStore(tmp_path / "cal", mid).save(CalibrationRecord.default(mid, prac))
    HudGuiCalibrationStore(tmp_path / "cal", mid).save(HudGuiCalibration.default(mid, prac))
    done = derive_render_variant(s, mid)
    assert {d["record"] for d in done} == {"aim_gain", "overlay", "hud_gui"} and all(d["from_key"] == prac.calibration_key() for d in done)
    st = calibration_status(s, mid)
    assert st.complete and st.aim_gain == "calibrated" and st.hud_gui == "saved"
    assert AimGainStore(tmp_path / "cal", mid).load(lean).profile_key == lean.calibration_key()
    assert derive_render_variant(s, mid) == []  # idempotent
    # a provisional (facts) gain is never copied
    other = lean.render_sibling(render_distance=6)
    s2 = s.model_copy(update={"client": other})
    for p in (tmp_path / "cal" / mid / "pixel").glob("*.json"):
        p.unlink()
    AimGainStore(tmp_path / "cal", mid).save(AimGain(counts_per_degree_yaw=6.67, counts_per_degree_pitch=6.67, source="facts"), prac)
    assert not any(d["record"] == "aim_gain" for d in derive_render_variant(s2, mid))


async def test_ensure_calibration_installs_a_derived_gain_over_the_provisional_one(tmp_path):
    from rsg.bodies.pixel.aim import AimGain, AimGainStore
    from rsg.perception.calibration.store import CalibrationRecord, CalibrationStore
    from rsg.runner.calibration_gate import ensure_profile_calibration

    prac = ClientSettingsProfile(render_distance=12, mouse_sensitivity=0.5)
    lean = prac.render_sibling(render_distance=8, max_fps=30)
    s = Settings().model_copy(update={"paths": Settings().paths.model_copy(update={"calibration_dir": tmp_path / "cal"}), "client": lean})
    AimGainStore(tmp_path / "cal", "m-t").save(AimGain(counts_per_degree_yaw=6.5, counts_per_degree_pitch=6.5, source="calibrated"), prac)
    CalibrationStore(tmp_path / "cal", "m-t").save(CalibrationRecord.default("m-t", prac))
    body = SimpleNamespace(actuator=SimpleNamespace(gain=AimGain(counts_per_degree_yaw=9.0, counts_per_degree_pitch=9.0, source="facts")))
    rep = await ensure_profile_calibration(body, s, machine_id="m-t")
    assert rep["actions"] == [] and {d["record"] for d in rep["derived"]} == {"aim_gain", "overlay"}
    assert body.actuator.gain.source == "calibrated" and body.actuator.gain.counts_per_degree_yaw == 6.5


# -- processes / options writer ----------------------------------------------------------------------------------


def test_a_game_on_instance_2_does_not_block_writing_instance_1(tmp_path):
    d1, d2 = tmp_path / "minecraft-rsg-practice", tmp_path / "minecraft-rsg-practice-2"
    cmd2 = f"/rt/java -Xmx1280M net.minecraft.client.main.Main --gameDir {d2} --assetsDir /a --accessToken X"
    assert clients_using(d2, [cmd2]) and not clients_using(d1, [cmd2])
    cmd1 = f"/rt/java -Xmx2G net.minecraft.client.main.Main --gameDir {d1} --assetsDir /a"
    assert clients_using(d1, [cmd1]) and not clients_using(d2, [cmd1])


def test_set_profile_refuses_while_the_game_runs(tmp_path):
    from rsg.live.instances import set_profile

    gd = write_instance(tmp_path, 2, profile="practice")
    inst = I.PracticeInstance(2, gd)
    r = set_profile(inst, "practice_lean", processes=lambda: [f"java net.minecraft.client.main.Main --gameDir {gd} --x 1"])
    assert r["ok"] is False and r["exit"] == 3 and inst.profile() == "practice"
    r = set_profile(inst, "practice_lean", processes=lambda: [])
    assert r["ok"] and inst.profile() == "practice_lean"


# -- memory guard / estimate / status ------------------------------------------------------------------------------


def test_memory_guard_thresholds_and_fail_closed():
    from rsg.live.instances import guard_needed, memory_guard

    assert memory_guard({"mem_free_pct": 31.0, "swap_free_gb": 1.6}).ok
    v = memory_guard({"mem_free_pct": 19.0, "swap_free_gb": 3.0})
    assert not v.ok and "19%" in v.reason
    v = memory_guard({"mem_free_pct": 39.0, "swap_free_gb": 0.73})
    assert not v.ok and "swap free 0.73 GB < 1.5 GB" in v.reason
    assert not memory_guard({"mem_free_pct": None, "swap_free_gb": 5.0}).ok
    i1, i2 = I.PracticeInstance(1, Path("/a")), I.PracticeInstance(2, Path("/b"))
    assert not guard_needed(i1, [i1]) and guard_needed(i1, [i1, i2]) and guard_needed(i2, [])


def test_guard_cli_logs_a_refusal(tmp_path, capsys):
    from rsg.live.instances import main

    log = tmp_path / "operator_log.md"
    rc = main(["guard", "--operator-log", str(log)], mach=lambda: {"mem_free_pct": 39.0, "swap_free_gb": 0.7})
    assert rc == 4 and "swap free" in log.read_text() and '"ok": false' in capsys.readouterr().out
    assert main(["guard"], mach=lambda: {"mem_free_pct": 39.0, "swap_free_gb": 2.0}) == 0


def test_estimate_matches_the_instance_1_measurement_and_ranks_profiles():
    from rsg.live.instances import estimate_footprint_mb, profile_estimates

    prac = estimate_footprint_mb(xmx_mb=2048, render_distance=12)
    assert abs(prac["total"] - 3755) <= 25  # footprint -p 6893, 2026-10-07 15:56
    est = profile_estimates()
    assert est["practice"]["total"] - est["practice_lean"]["total"] > 900
    assert est["practice_lean_rd6"]["total"] < est["practice_lean"]["total"]
    assert estimate_footprint_mb(xmx_mb=1280, render_distance=8, rosetta=False)["rosetta"] == 0


def test_status_rows_without_touching_sockets(tmp_path):
    from rsg.live.instances import instance_row, status

    gd = write_instance(tmp_path, 2, profile="practice_lean")
    inst = I.PracticeInstance(2, gd)
    row = instance_row(inst, query=False, pid_of=lambda i: None)
    assert row["profile"] == "practice_lean" and row["render_distance"] == 8 and row["max_fps"] == 30 and row["running"] is False
    st = status(query=False, instances=[inst], mach=lambda: {"mem_free_pct": 30.0, "swap_free_gb": 1.0, "disk_free_gb": 10.0})  # disk too full for swap to grow
    assert st["guard"]["ok"] is False and st["instances"][0]["oracle_port"] == 47625


# -- heartbeats and the shared pause -------------------------------------------------------------------------------


def test_each_instance_beats_into_its_own_file_and_one_pause_stops_all(tmp_path, monkeypatch):
    from rsg.shell.operator_pause import OperatorGate, OperatorPause, SessionHeartbeat, heartbeat_path, heartbeat_paths

    monkeypatch.setenv("RSG_OPERATOR_DIR", str(tmp_path / "op"))
    assert heartbeat_path() == heartbeat_path(1) == tmp_path / "op" / "agent_session.json"
    assert heartbeat_path(2) == tmp_path / "op" / "agent_session.i2.json"
    g1 = OperatorGate(OperatorPause(), SessionHeartbeat(heartbeat_path(1), input_path="mod"))
    g2 = OperatorGate(OperatorPause(), SessionHeartbeat(heartbeat_path(2), input_path="mod"))
    g1.beat("i1")
    g2.beat("i2")
    assert {p.name for p in heartbeat_paths()} == {"agent_session.json", "agent_session.i2.json"}
    assert not g1.closed() and not g2.closed()
    OperatorPause().set_paused("hotkey", by="test")
    assert g1.closed() and g2.closed()


def test_background_input_with_an_instance_never_looks_for_the_os_window(tmp_path, monkeypatch):
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, install_ruleset
    from rsg.live import background as bgmod
    import rsg.live.macos as macos
    from rsg.shell.mod_window import ModGameWindow

    monkeypatch.setenv("RSG_OPERATOR_DIR", str(tmp_path / "op"))
    monkeypatch.setattr(macos, "find_game_window", lambda *a, **k: pytest.fail("instance mode must not look up the OS window"))
    rs = Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, run_id="t-inst")
    install_ruleset(rs)
    gd = write_instance(tmp_path, 2, profile="practice_lean")
    inst = I.PracticeInstance(2, gd)
    monkeypatch.setattr(I.PracticeInstance, "java_pid", lambda self, **k: 5555)
    view = SimpleNamespace(frame_export_enabled=True, frame_port=47626)
    client = SimpleNamespace(config=SimpleNamespace(mod_config=lambda: view, resolve_token=lambda: TOKEN), connected=False)
    bg = bgmod.BackgroundInput(rs, client=client, instance=inst)
    r = bg.activate()
    assert r["ok"] and r["instance"] == 2 and r["window"]["pid"] == 5555
    grabber = bg.frame_grabber()
    win = bg.game_window(Settings(), rs, grabber)
    assert isinstance(win, ModGameWindow)
    gate = bg.operator_gate()
    assert gate.heartbeat.path.name == "agent_session.i2.json" and gate.heartbeat.input_path == "mod"
    legacy = bgmod.BackgroundInput(rs, client=client)
    assert legacy.game_window(Settings(), rs, grabber) is None and legacy.operator_gate() is None


def test_live_run_instance_selection(tmp_path, monkeypatch):
    from rsg.live.__main__ import parser, select_instance

    monkeypatch.setenv("RSG_PRACTICE_GAME_DIR", "placeholder")  # recorded, so select_instance's export is undone after the test
    monkeypatch.delenv("RSG_PRACTICE_GAME_DIR")
    monkeypatch.setattr(I, "APP_SUPPORT", tmp_path)
    write_instance(tmp_path, 2, profile="practice_lean")
    a = parser().parse_args(["run", "S1_wood_to_stone"])
    assert select_instance(a) == (None, None, None)  # legacy: untouched
    a = parser().parse_args(["run", "S1_wood_to_stone", "--instance", "2"])
    assert "needs --background" in select_instance(a)[2]
    a = parser().parse_args(["run", "S1_wood_to_stone", "--instance", "2", "--background", "--profile", "practice"])
    assert "runs profile practice_lean" in select_instance(a)[2]
    a = parser().parse_args(["run", "S1_wood_to_stone", "--instance", "3", "--background"])
    assert "no game directory" in select_instance(a)[2]
    a = parser().parse_args(["run", "S1_wood_to_stone", "--instance", "2", "--background"])
    inst, prof, refusal = select_instance(a)
    assert refusal is None and inst.n == 2 and prof == "practice_lean"
    import os

    assert os.environ["RSG_PRACTICE_GAME_DIR"] == str(tmp_path / "minecraft-rsg-practice-2")


def test_attempt_rows_and_folders_name_the_instance(tmp_path):
    from rsg.live.director import DirectorOptions
    from rsg.live.paths import LivePaths

    lp = LivePaths(tmp_path)
    assert lp.attempts_for(2) == tmp_path / "attempts" / "i2" and lp.attempts_for(None) == tmp_path / "attempts"
    assert lp.results == tmp_path / "attempts" / "results.json"
    assert DirectorOptions(out_root=tmp_path).instance is None


# -- the instance maker ------------------------------------------------------------------------------------------------


def _source(tmp_path: Path) -> Path:
    src = write_instance(tmp_path / "app", 1, profile="practice")
    (src / "config" / "rsg-practice.json.bak-20261006-020852").write_text("{}")
    (src / "config" / "fabric").mkdir()
    (src / "config" / "fabric" / "indigo-renderer.properties").write_text("x=1\n")
    (src / "mods").mkdir()
    (src / "mods" / "rsg-practice-0.1.0.jar").write_bytes(b"PK\x03\x04jar")
    w = src / "saves" / "New World"
    (w / "region").mkdir(parents=True)
    (w / "level.dat").write_bytes(b"\x0a" * 64)
    (w / "region" / "r.0.0.mca").write_bytes(b"\x00" * 8192)
    (w / "session.lock").write_bytes(b"\xe2\x98\x83")
    for d in ("logs", "screenshots", "crash-reports", "mods-backup", "rsg-practice"):
        (src / d).mkdir()
        (src / d / "x.txt").write_text("skip me")
    (src / "rsg-practice.marker.json").write_text("{}")
    (src / "usercache.json").write_text("[]")
    return src


def test_make_instance_copies_reconfigures_and_writes_the_launcher_steps(tmp_path):
    from rsg.practice.make_instance import MakeInstanceError, make_instance

    src = _source(tmp_path)
    dst = tmp_path / "app" / "minecraft-rsg-practice-2"
    live = tmp_path / "live"
    out = make_instance(2, "practice_lean", src=src, dst=dst, live_dir=live, window_pt=(1496, 900), processes=lambda: [], sleep=lambda s: None)
    text = json.dumps(out)
    assert TOKEN not in text
    assert (dst / "mods" / "rsg-practice-0.1.0.jar").is_file() and (dst / "config" / "fabric" / "indigo-renderer.properties").is_file()
    assert (dst / "saves" / "New World" / "region" / "r.0.0.mca").stat().st_size == 8192
    assert not (dst / "saves" / "New World" / "session.lock").exists()
    for skipped in ("logs", "screenshots", "crash-reports", "mods-backup", "rsg-practice", "rsg-practice.marker.json"):
        assert not (dst / skipped).exists(), skipped
    assert not list((dst / "config").glob("*.bak-*"))
    cfg = json.loads((dst / "config" / "rsg-practice.json").read_text())
    assert cfg["oracle"]["port"] == 47625 and cfg["frame_export"]["port"] == 47626 and cfg["oracle"]["token"] == TOKEN
    assert cfg["autoload_world"] == "New World" and cfg["frame_export"]["enabled"] is True
    assert I.detect_profile(dst) == "practice_lean" and I.detect_profile(src) == "practice"  # source untouched
    entry = json.loads((live / "instance2_launcher_entry.json").read_text())["profile"]
    assert entry["name"] == "RSG Practice 2 (Fabric)" and entry["gameDir"] == str(dst) and entry["lastVersionId"] == "fabric-loader-0.19.5-1.16.1"
    assert entry["javaArgs"] == "-Xmx1280M -Xms512M -XX:+UseG1GC -XX:MaxGCPauseMillis=50" and entry["resolution"] == {"width": 1496, "height": 900}
    md = (live / "INSTANCE2_SETUP.md").read_text()
    assert "New installation" in md and "More options" in md and "JVM arguments" in md and str(dst) in md and TOKEN not in md
    with pytest.raises(MakeInstanceError):
        make_instance(2, "practice_lean", src=src, dst=dst, live_dir=live, processes=lambda: [], sleep=lambda s: None)
    with pytest.raises(MakeInstanceError):
        make_instance(2, "practice_lean", src=src, dst=dst, live_dir=live, force=True, processes=lambda: [f"java net.minecraft.client.main.Main --gameDir {dst} --x"], sleep=lambda s: None)


def test_world_copy_recopies_what_changed_during_the_copy(tmp_path):
    from rsg.practice.make_instance import copy_tree_stable

    src, dst = tmp_path / "w", tmp_path / "copy"
    src.mkdir()
    (src / "level.dat").write_bytes(b"old")
    (src / "keeps_changing.dat").write_bytes(b"0")
    n = {"i": 0}

    def saving(_s: float) -> None:  # the game saves while we copy
        n["i"] += 1
        if n["i"] == 1:
            (src / "level.dat").write_bytes(b"new")
        (src / "keeps_changing.dat").write_bytes(str(n["i"]).encode())

    rep = copy_tree_stable(src, dst, passes=3, sleep=saving)
    assert (dst / "level.dat").read_bytes() == b"new"
    assert rep.passes == 3 and "level.dat" in rep.recopied and rep.unstable == ["keeps_changing.dat"]


def test_oracle_cli_instance_flag_dials_that_instance(tmp_path, monkeypatch):
    from rsg.practice import oracle_cli as oc

    monkeypatch.setattr(I, "APP_SUPPORT", tmp_path)
    write_instance(tmp_path, 2)
    args = oc.parser().parse_args(["hello", "--instance", "2"])
    client = oc.make_client(args, {})
    assert client.config.port == 47625 and client.config.game_dir == tmp_path / "minecraft-rsg-practice-2"


def test_inspect_finds_the_newest_attempt_across_instance_folders(tmp_path):
    from rsg.live.inspect import latest_attempt

    for rel in ("S1_wood_to_stone/20261007-150000-direct", "i2/S1_wood_to_stone/20261007-160000-commander-i2", "i1/S1_wood_to_stone/20261007-155000-direct-i1"):
        d = tmp_path / rel
        d.mkdir(parents=True)
        (d / "spec.json").write_text("{}")
    assert latest_attempt(tmp_path).name == "20261007-160000-commander-i2"
    assert latest_attempt(tmp_path, "S1_wood_to_stone").name == "20261007-160000-commander-i2"


def test_guard_waives_swap_headroom_when_disk_can_grow_swap():
    from rsg.live.instances import memory_guard

    assert memory_guard({"mem_free_pct": 42.0, "swap_free_gb": 1.38, "disk_free_gb": 41.4}).ok
    v = memory_guard({"mem_free_pct": 42.0, "swap_free_gb": 1.38, "disk_free_gb": 14.0})
    assert not v.ok and "swap cannot grow" in v.reason
    assert not memory_guard({"mem_free_pct": 12.0, "swap_free_gb": 5.0, "disk_free_gb": 100.0}).ok
