"""The live toolbox restored after the 2026-10-07 reboot (docs/LIVE_RULES.md "Tools"): output roots,
the Terminal relay, window / launcher gates, probes, attempt inspection, the scoreboard, flags, perc."""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from rsg.core.config import PROJECT_ROOT, Settings
from rsg.core.errors import NotConfigured
from rsg.live import inspect as insp
from rsg.live import launcher, probe, scoreboard, terminal, window
from rsg.live.__main__ import default_out
from rsg.live.bench import default_out as bench_default_out
from rsg.live.flags import feature_flags, flags_cell
from rsg.live.paths import is_temporary, live_paths, live_root
from rsg.live.perc import fit, read_frame


# -- output roots ---------------------------------------------------------------------------------------------
def _settings(live_dir=None):
    data = {"paths": {"live_dir": str(live_dir)}} if live_dir is not None else {}
    return Settings.model_validate(data)


def test_default_out_is_the_persistent_live_workspace_never_tmp():
    s = _settings()
    assert s.paths.live_dir == PROJECT_ROOT.parent / "live"
    assert default_out(s) == PROJECT_ROOT.parent / "live" / "attempts"
    assert bench_default_out(s) == PROJECT_ROOT.parent / "live" / "bench"
    assert not is_temporary(default_out(s))
    persistent = Path("/Users/someone/rsg/live")
    assert default_out(_settings(persistent)) == persistent / "attempts"
    lp = live_paths(_settings(persistent))
    assert lp.scoreboard == persistent / "night" / "SCOREBOARD.md" and lp.jobs == persistent / "jobs" and lp.results == persistent / "attempts" / "results.json"


@pytest.mark.parametrize("tmp", ["/tmp/live", "/private/tmp/claude-501/x/scratchpad/live", "/var/folders/ab/T/live"])
def test_temporary_live_roots_are_refused(tmp):
    assert is_temporary(tmp)
    with pytest.raises(NotConfigured, match="RSG__PATHS__LIVE_DIR|temporary"):
        live_root(_settings(tmp))
    with pytest.raises(NotConfigured):
        default_out(_settings(tmp))


def test_live_dir_from_env():
    s = Settings.load(env={"RSG__PATHS__LIVE_DIR": "/Users/someone/elsewhere/live"})
    assert default_out(s) == Path("/Users/someone/elsewhere/live/attempts")


# -- Terminal relay -----------------------------------------------------------------------------------------------
def test_terminal_main_runs_module_through_the_runner(tmp_path, capsys, monkeypatch):
    seen = {}

    def runner(argv, *, jobs_dir, timeout_s, env, cwd, echo):
        seen.update(argv=argv, jobs=jobs_dir, timeout=timeout_s, env=env)
        return {"rc": 3, "stdout": "out\n", "stderr": "", "timed_out": False, "job": str(jobs_dir / "1")}

    monkeypatch.setenv("RSG_TEST_ONLY", "1")
    monkeypatch.setenv("HOME_SECRET_NOT_EXPORTED", "x")
    monkeypatch.setenv("RSG_PRACTICE_TOKEN", "a" * 64)
    rc = terminal.main(["--timeout", "9", "--jobs", str(tmp_path), "--", "-m", "rsg.live.window", "info"], runner=runner)
    assert rc == 3 and capsys.readouterr().out == "out\n"
    import sys

    assert seen["argv"] == [sys.executable, "-m", "rsg.live.window", "info"]
    assert seen["jobs"] == tmp_path and seen["timeout"] == 9.0
    assert all(k.startswith("RSG") for k in seen["env"]) and "HOME_SECRET_NOT_EXPORTED" not in seen["env"]
    assert "RSG_PRACTICE_TOKEN" not in seen["env"] and seen["env"].get("RSG_TEST_ONLY") == "1"


def test_terminal_timeout_and_relay(tmp_path, capsys):
    to = lambda argv, **k: {"rc": None, "stdout": "", "stderr": "", "timed_out": True, "job": "j"}  # noqa: E731
    assert terminal.main(["--jobs", str(tmp_path), "--", "true"], runner=to) == 124
    ok = lambda argv, **k: {"rc": 0, "stdout": json.dumps({"argv": argv}), "stderr": "", "timed_out": False}  # noqa: E731
    assert terminal.relay("rsg.live.window", ["--here", "info"], runner=ok, jobs_dir=tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["argv"][1:] == ["-m", "rsg.live.window", "--here", "info"]


def test_needs_relay(monkeypatch):
    monkeypatch.delenv(terminal.IN_TERMINAL_ENV, raising=False)
    assert terminal.needs_relay(("screen_recording",), {"screen_recording": False})
    assert terminal.needs_relay(("screen_recording",), {"screen_recording": None})
    assert not terminal.needs_relay(("screen_recording",), {"screen_recording": True})
    monkeypatch.setenv(terminal.IN_TERMINAL_ENV, "1")
    assert not terminal.needs_relay(("screen_recording",), {"screen_recording": False})


# -- window ---------------------------------------------------------------------------------------------------
def W(wid, pid, owner, title, rect, layer=0):
    return SimpleNamespace(window_id=wid, owner_pid=pid, owner_name=owner, title=title, bounds_pt=rect, scale=2.0, layer=layer, on_screen=True)


def test_covered_fraction_and_game_report():
    assert window.covered_fraction((0, 0, 100, 100), []) == 0.0
    assert window.covered_fraction((0, 0, 100, 100), [(0, 0, 50, 100)]) == pytest.approx(0.5, abs=0.03)
    assert window.covered_fraction((0, 0, 100, 100), [(-10, -10, 200, 200)]) == 1.0
    wins = [W(1, 50, "Dock", "", (0, 0, 2000, 2000), layer=20), W(2, 7, "Safari", "Mail", (0, 0, 748, 900)), W(3, 9, "java", "Minecraft* 1.16.1 - RSG PRACTICE", (0, 0, 1496, 900)), W(4, 9, "java", "", (0, 0, 10, 10))]
    rep = window.game_report(wins, r"^Minecraft\*? 1\.16\.1")
    g = rep["game_windows"][0]
    assert rep["count"] == 1 and g["practice"] and g["front_index"] == 2
    assert g["covered_fraction"] == pytest.approx(0.5, abs=0.03)  # the Dock is ignored, Safari covers half


def test_image_stats():
    img = np.zeros((10, 20, 3), np.uint8)
    img[:, 10:] = 200
    st = window.image_stats(img)
    assert st["size_px"] == [20, 10] and st["black_fraction"] == 0.5 and len(st["sha1"]) == 16


# -- launcher -------------------------------------------------------------------------------------------------
def _state(**kw):
    base = dict(screen_locked=False, operator_paused=False, game_running=False, launcher_window=(100, 100, 800, 600), launcher_front=True, topmost_pid_at_point=42, launcher_pids=(42,), point=(500.0, 400.0))
    base.update(kw)
    return launcher.ClickState(**base)


def test_launcher_click_gates():
    assert launcher.click_refusal(_state()) is None
    assert "locked" in launcher.click_refusal(_state(screen_locked=True))
    assert "locked" in launcher.click_refusal(_state(screen_locked=None))
    assert "operator pause" in launcher.click_refusal(_state(operator_paused=True))
    assert "game is running" in launcher.click_refusal(_state(game_running=True))
    assert "outside" in launcher.click_refusal(_state(point=(50.0, 50.0)))
    assert "frontmost" in launcher.click_refusal(_state(launcher_front=False))
    assert "covers" in launcher.click_refusal(_state(topmost_pid_at_point=7))
    assert "no window" in launcher.click_refusal(_state(launcher_pids=()))


def test_launcher_geometry_and_window_helpers():
    assert launcher.window_px_to_screen((100, 50, 800, 600), 2.0, 400, 200) == (300.0, 150.0)
    wins = [W(1, 7, "Safari", "x", (0, 0, 300, 300)), W(2, 42, "Minecraft Launcher", "", (100, 100, 800, 600)), W(3, 9, "java", "Minecraft* 1.16.1", (0, 0, 1496, 900))]
    assert launcher.topmost_pid_at(wins, 150, 150) == 7 and launcher.topmost_pid_at(wins, 500, 500) == 42
    assert launcher.game_running(wins) and not launcher.game_running(wins[:2])
    assert launcher.launcher_window(wins, (42,)).window_id == 2


# -- probe ----------------------------------------------------------------------------------------------------
def test_probe_parsers_and_verdict(monkeypatch):
    monkeypatch.setattr(probe.sys, "platform", "darwin")  # the Mac's readings; Linux reads /proc/meminfo (EC2)
    assert probe.parse_memory_pressure("The system has 17179869184 (4194304 pages with a page size of 4096).\nSystem-wide memory free percentage: 41%\n") == 41.0
    assert probe.parse_swapusage("vm.swapusage: total = 4096.00M  used = 1024.00M  free = 3072.00M  (encrypted)") == 3.0
    assert probe.parse_swapusage("vm.swapusage: total = 0.00M  used = 0.00M  free = 0.00M") == 0.0
    v = probe.machine_verdict(30.0, 3.0, 100.0)
    assert v["torch_ok"] and v["video_ok"]
    v = probe.machine_verdict(20.0, 3.0, 4.0)
    assert not v["torch_ok"] and not v["video_ok"]
    fake = lambda cmd, **k: SimpleNamespace(stdout="free percentage: 50%" if cmd[0] == "memory_pressure" else "free = 2.50G")  # noqa: E731
    assert probe.machine(run=fake)["swap_free_gb"] == 2.5


def test_wait_ready_polls_until_ready(capsys):
    states = iter([
        {"oracle": {"ok": False}, "operator": {"paused": False}, "screen_locked": False, "machine": {"torch_ok": True}},
        {"oracle": {"ok": True}, "operator": {"paused": True}, "screen_locked": False, "machine": {"torch_ok": True}},
        {"oracle": {"ok": True}, "operator": {"paused": False}, "screen_locked": False, "machine": {"torch_ok": True}},
    ])
    slept = []
    rc = probe.main(["wait-ready", "--interval", "1"], snap=lambda: next(states), sleep=slept.append)
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ready"] and slept == [1.0, 1.0]
    assert probe.readiness({"oracle": {"ok": True}, "screen_locked": None}, ("unlocked",)) == ["screen locked or unknown"]
    assert probe.main(["wait-ready", "--need", "bogus"], snap=lambda: {}) == probe.EXIT_REFUSED


class _Tick:
    def __init__(self):
        self.frozen = False
        self.calls = []

    async def connect(self):
        return None

    async def call(self, op, args=None):
        self.calls.append(op)
        if op == "tick.freeze":
            self.frozen = True
        elif op == "tick.unfreeze":
            self.frozen = False
        return {"frozen": self.frozen}

    async def close(self):
        pass


def test_freeze_check_ends_unfrozen_and_respects_the_operator_pause(capsys):
    c = _Tick()
    assert probe.main(["freeze-check", "--cycles", "3"], client_factory=lambda: c, paused=lambda: False) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["all_frozen_when_asked"] and len(out["cycles"]) == 3 and not c.frozen
    c2 = _Tick()
    assert probe.main(["freeze-check"], client_factory=lambda: c2, paused=lambda: True) == probe.EXIT_REFUSED
    assert c2.calls == []


# -- inspect --------------------------------------------------------------------------------------------------
def _attempt(root, seg, aid, *, outcome="failed", igt=120.0, flags=None, oracle=True):
    d = root / seg / aid
    (d / "frames").mkdir(parents=True)
    (d / "spec.json").write_text("{}")
    (d / "model_calls.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"role": "commander", "model": "claude-sonnet-5-5", "outcome": "ok", "latency_ms": 2000, "tokens_in": 100, "tokens_out": 10},
        {"role": "commander.escalation", "model": "claude-opus-5-5", "outcome": "error", "latency_ms": 1000},
    ]) + "\n")
    (d / "commander.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"kind": "program", "no": 1, "model": "claude-sonnet-5-5", "intent": "chop the tree", "steps": [{"op": "gather", "args": "log 3"}]},
        {"kind": "line", "tag": "FALLBACK", "text": "coded fallback after a timeout"},
        {"kind": "step", "op": "gather", "outcome": "ok", "reason": "", "igt_used_s": 40.0, "verify": []},
        {"kind": "call", "role": "commander", "model": "claude-sonnet-5-5", "latency_s": 2.0},
    ]) + "\n")
    (d / "decisions.jsonl").write_text("\n".join(json.dumps(r) for r in [{"kind": "milestone_reached", "milestone": "first_log"}, {"kind": "skill_finished", "skill": "gather", "status": "ok", "reason": None}, {"kind": "cycle"}]) + "\n")
    if oracle:
        (d / "oracle.jsonl").write_text("\n".join(json.dumps(r) for r in [{"igt_used_s": 0.0, "inventory": {}}, {"igt_used_s": 30.0, "inventory": {"minecraft:oak_log": 1}}]) + "\n")
    row = {"attempt_id": aid, "segment": seg, "started": f"2026-10-07T{aid[9:11]}:{aid[11:13]}:00", "arbiter": "commander", "outcome": outcome, "failure_cause": "" if outcome == "passed" else "ran out of IGT",
           "igt_s": igt, "rta_s": igt * 3, "scenario": {"id": "x", "variant": 2}, "mode": "training/trainer", "input_path": "mod", "capture_path": "mod",
           "model_calls": {"by_role": {"commander": {"calls": 3}, "commander.glance": {"calls": 2}}}, "evidence_dir": str(d), "flags": flags or {"on": []}}
    (d / "summary.json").write_text(json.dumps(row))
    return d, row


def test_inspect_summary_trace_latest(tmp_path, capsys):
    d1, _ = _attempt(tmp_path, "S1_wood_to_stone", "20261007-100000-commander")
    d2, _ = _attempt(tmp_path, "S2_portal", "20261007-110000-commander")
    assert insp.latest_attempt(tmp_path) == d2
    assert insp.latest_attempt(tmp_path, "S1_wood_to_stone") == d1
    s = insp.summarize(d1)
    assert s["calls_by_model"] == {"commander:claude-sonnet-5-5": 1, "commander.escalation:claude-opus-5-5": 1}
    assert s["tokens_by_model"]["commander.escalation:claude-opus-5-5"]["errors"] == 1
    assert s["programs"] == 1 and s["fallbacks"] == ["coded fallback after a timeout"] and s["steps"] == {"gather:ok": 1}
    assert s["milestones"] == ["first_log"] and s["oracle_milestones"].get("log") == 30
    assert s["result"]["outcome"] == "failed" and s["result"]["input_path"] == "mod"
    got = []
    insp.trace(d1, emit=got.append)
    assert any(l.startswith("P1 ") for l in got) and any(l.startswith("S gather ok") for l in got) and any(l.startswith("D milestone_reached") for l in got)
    assert not any("cycle" in l for l in got)
    assert insp.main(["--root", str(tmp_path), "latest"]) == 0 and capsys.readouterr().out.strip() == str(d2)


def test_trace_follow_stops_when_the_attempt_ends(tmp_path):
    d, _ = _attempt(tmp_path, "S1", "20261007-100000-commander")
    (d / "summary.json").unlink()
    polls = []

    def sleep(s):
        polls.append(s)
        if len(polls) == 2:
            (d / "summary.json").write_text("{}")

    insp.trace(d, follow=True, interval=0.5, emit=lambda s: None, sleep=sleep)
    assert polls == [0.5, 0.5]


# -- scoreboard -----------------------------------------------------------------------------------------------
def test_scoreboard_render_notes_and_hand_written_sections(tmp_path):
    from rsg.live.evidence import record_attempt

    results = tmp_path / "attempts" / "results.json"
    rows = []
    for i, (oc, igt) in enumerate([("passed", 200.0), ("failed", 600.0), ("passed", 260.0), ("infra:usage_limit", 10.0)]):
        _, row = _attempt(tmp_path / "attempts", "S1_wood_to_stone", f"20261007-1{i}0000-commander", outcome=oc, igt=igt, flags={"on": ["commander.progression_context"]} if i == 2 else None)
        record_attempt(results, "S1_wood_to_stone", row, title="wood to stone")
        rows.append(row)
    notes = tmp_path / "night" / "scoreboard_notes.json"
    scoreboard.set_note(notes, rows[1]["attempt_id"], cause="gather looped on a leaf | block", fix="no-progress guard (DECISIONS 14:00)")
    scoreboard.set_note(notes, rows[0]["attempt_id"], invalid="portal residue from an earlier run")
    out = tmp_path / "night" / "SCOREBOARD.md"
    out.write_text("# Night scoreboard\n\nintro by hand\n\n## Stage 3 review (hand-written)\n\nkeep me\n")
    text = scoreboard.build(results, out, notes)
    assert text.startswith("# Night scoreboard\n\nintro by hand") and "keep me" in text
    assert scoreboard.BEGIN in text and scoreboard.END in text
    assert "## S1_wood_to_stone - wood to stone" in text
    assert "1/2 passed" in text and "2 invalid / infra excluded" in text and "median IGT of passes 260 s" in text
    assert "INVALID (portal residue from an earlier run)" in text
    assert "gather looped on a leaf / block" in text and "no-progress guard" in text  # pipes escaped
    assert "commander.progression_context" in text and "defaults" in text
    assert "training/trainer / mod / mod" in text and "log@30" in text and "5 (commander 3, glance 2)" in text
    # a rebuild replaces only the block
    out.write_text(out.read_text() + "\n## Later notes\n\nalso keep\n")
    text2 = scoreboard.build(results, out, notes)
    assert text2.count(scoreboard.BEGIN) == 1 and "also keep" in text2 and "keep me" in text2
    scoreboard.set_note(notes, rows[0]["attempt_id"], invalid=False)
    assert "invalid" not in json.loads(notes.read_text())[rows[0]["attempt_id"]]


def test_scoreboard_new_file_and_empty_results(tmp_path):
    out = tmp_path / "SCOREBOARD.md"
    text = scoreboard.build(tmp_path / "missing.json", out, tmp_path / "notes.json")
    assert text.startswith("# Stage scoreboard") and "No attempts recorded yet." in text
    assert scoreboard.main(["build", "--results", str(tmp_path / "missing.json"), "--out", str(out), "--notes", str(tmp_path / "n.json")]) == 0


# -- flags ----------------------------------------------------------------------------------------------------
def test_feature_flags_record():
    f = feature_flags({"progression_context": True}, env={"RSG_SENTINEL": "1"})
    assert f["commander"]["progression_context"] and not f["commander"]["objective_tree"]
    assert f["on"] == ["commander.progression_context", "sentinel"]
    assert feature_flags(None, env={})["on"] == []
    assert flags_cell({"flags": f}) == "commander.progression_context, sentinel"
    assert flags_cell({"flags": {"on": []}}) == "defaults" and flags_cell({}) == "?"


# -- perc -----------------------------------------------------------------------------------------------------
def test_perc_fit_and_read_frame():
    px = np.zeros((900, 1496, 3), np.uint8)
    same, note = fit(px, (1496, 900), "auto")
    assert same is px and note is None
    big, note = fit(px, (2992, 1800), "auto")
    assert big.shape == (1800, 2992, 3) and "resized 1496x900" in note
    assert fit(px, (2992, 1800), "off")[0] is px

    class Src:
        def __init__(self, ch, fail=False):
            self.channel = SimpleNamespace(value=ch)
            self.fail = fail

        def read_frame(self, frame, stamp):
            if self.fail:
                raise RuntimeError("boom")
            return SimpleNamespace(status=SimpleNamespace(value="ok"), confidence=0.9, value={"y": 64}, detail=None)

    out = read_frame({"a": Src("f3"), "b": Src("chat", fail=True), "c": Src("hud")}, px, only=["f3", "chat"])
    assert out["f3"]["value"] == {"y": 64} and out["f3"]["status"] == "ok"
    assert out["chat"]["error"].startswith("RuntimeError") and "hud" not in out and set(out["ms"]) == {"f3", "chat"}
