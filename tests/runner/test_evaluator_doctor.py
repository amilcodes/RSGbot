"""The evaluator child processes and ``rsg doctor``."""

import subprocess
from pathlib import Path
import sys

import pytest

from rsg.core.availability import Availability
from rsg.core.config import ENABLEMENT, Settings
from rsg.core.ruleset import ResetRegime, TimingTier
from rsg.runner.doctor import DoctorReport, enablement_reports, run_doctor, summarise
from rsg.runner.evaluator import POSTRUN_VERDICTS, EvaluatorProcess, during_command, postrun_command, run_postrun


def test_commands_mirror_the_eval_module(tmp_path):
    from rsg.eval.process import evaluator_command, postrun_command as eval_postrun

    a = during_command("r1", TimingTier.PAUSE, tmp_path / "stop", agent_run_log_dir=tmp_path / "run", regime=ResetRegime.NO_RESET)
    b = evaluator_command("r1", TimingTier.PAUSE, tmp_path / "stop", agent_run_log_dir=tmp_path / "run", regime=ResetRegime.NO_RESET)
    assert a == b
    c = postrun_command("r1", tmp_path / "run", tmp_path / "world", source_root=tmp_path, config_hash="h", declaration=tmp_path / "RULESET.md")
    d = eval_postrun("r1", tmp_path / "run", tmp_path / "world", source_root=tmp_path, config_hash="h", declaration=tmp_path / "RULESET.md")
    assert c == d
    assert "--world-dir" not in postrun_command("r1", tmp_path / "run", None)


def test_during_command_needs_the_run_log_dir(tmp_path):
    with pytest.raises(ValueError):
        during_command("r1", TimingTier.PAUSE, tmp_path / "stop", agent_run_log_dir="")


class FakeProc:
    def __init__(self, argv, **kw):
        self.argv = argv
        self.stderr = None
        self.waited = None

    def wait(self, timeout=None):
        self.waited = timeout
        return 4

    def kill(self):
        pass


def test_evaluator_process_start_and_stop(tmp_path):
    run_dir = tmp_path / "runs" / "r9"
    run_dir.mkdir(parents=True)
    spawned = []

    def popen(argv, **kw):
        p = FakeProc(argv)
        spawned.append(p)
        return p

    ev = EvaluatorProcess.for_run("r9", TimingTier.PAUSE, run_dir, popen=popen)
    assert ev.stop_file.parent == run_dir.parent  # outside the run dir the evaluator may not read
    assert ev.start()
    assert spawned[0].argv[:4] == [sys.executable, "-m", "rsg.eval", "during"]
    assert ev.stop(timeout_s=1.0) == 4
    assert ev.stop_file.read_text().strip() == "r9"


def test_evaluator_process_reports_a_failed_spawn(tmp_path):
    def popen(argv, **kw):
        raise OSError("no python")

    ev = EvaluatorProcess.for_run("r9", TimingTier.PAUSE, tmp_path / "r9", popen=popen)
    assert ev.start() is False and "no python" in (ev.error or "")
    assert ev.stop() is None


def test_postrun_verdicts():
    def run(argv, **kw):
        return subprocess.CompletedProcess(argv, 2)

    assert run_postrun(["x"], run=run) == (2, "unverifiable")
    assert set(POSTRUN_VERDICTS) == {0, 1, 2, 3, 4}


def test_every_enablement_row_is_reported_and_unconfigured_ones_say_what_to_set():
    s = Settings.load(env={})
    rows = enablement_reports(s, env={})
    assert [r.component for r in rows] == [i.component for i in ENABLEMENT]
    by = {r.component: r for r in rows}
    assert by["strategist.anthropic"].availability is Availability.NOT_CONFIGURED
    assert "ANTHROPIC_API_KEY" in by["strategist.anthropic"].detail
    assert by["guards.game_dir"].availability is Availability.NOT_CONFIGURED
    assert "docs/ENABLING.md#" in by["assets.client_jar"].enable_hint
    configured = enablement_reports(s, env={"ANTHROPIC_API_KEY": "x"})
    assert {r.component: r for r in configured}["strategist.anthropic"].availability is Availability.UNTESTED


def test_doctor_module_checks_fail_closed(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    s = Settings.load(env={"RSG__PATHS__MINECRAFT_DIR": str(game)})
    rep = run_doctor(s, env={}, components=["assets.client_jar", "guards.game_dir", "arbiter.jev", "eval.mods", "motor.policy", "perception.detector", "practice.preflight"])
    assert isinstance(rep, DoctorReport)
    by = {r.component: r for r in rep.checks}
    assert by["assets.client_jar"].availability is Availability.NOT_CONFIGURED  # NotConfigured stays NOT_CONFIGURED
    assert "paths.client_jar_path" in by["assets.client_jar"].detail + by["assets.client_jar"].enable_hint
    assert by["guards.game_dir"].availability is Availability.AVAILABLE
    assert by["arbiter.coded"].availability is Availability.AVAILABLE
    assert by["arbiter.jev"].availability is Availability.NOT_CONFIGURED
    assert by["eval.mods"].availability is Availability.NOT_CONFIGURED
    assert by["practice.preflight"].availability is Availability.AVAILABLE
    assert not rep.ruleset_ready()
    text = summarise(rep)
    assert "ENABLEMENT" in text and "ruleset run ready: no" in text


def _ready_checks(kill_switch: Availability | None):
    from rsg.core.availability import HealthReport

    need = DoctorReport.REQUIRED_AVAILABLE
    checks = [HealthReport(component=c, availability=Availability.AVAILABLE, detail="ok") for c in need]
    if kill_switch is not None:
        checks.append(HealthReport(component="shell.kill_switch", availability=kill_switch, detail="x"))
    return DoctorReport([], checks)


def test_ruleset_ready_needs_the_kill_switch():
    assert not _ready_checks(None).ruleset_ready()
    rep = _ready_checks(Availability.NOT_CONFIGURED)
    assert not rep.ruleset_ready()
    assert any("shell.kill_switch" in b for b in rep.ruleset_blockers())
    assert "blocking: shell.kill_switch" in summarise(rep)
    assert _ready_checks(Availability.UNTESTED).ruleset_ready()  # installed and listening
    assert _ready_checks(Availability.AVAILABLE).ruleset_ready()


def test_a_broken_check_is_unavailable_but_not_configured_stays_not_configured():
    from rsg.core.errors import NotConfigured
    from rsg.runner.doctor import _guarded

    def broken():
        raise RuntimeError("bug")

    def missing():
        raise NotConfigured("x.y", "set x.y", config_key="x.y")

    assert _guarded("c", broken)[0].availability is Availability.UNAVAILABLE
    r = _guarded("c", missing)[0]
    assert (r.component, r.availability, r.detail) == ("x.y", Availability.NOT_CONFIGURED, "set x.y")
    assert "config x.y" in r.enable_hint


def test_evaluator_stderr_goes_to_a_file_not_a_pipe(tmp_path):
    seen = {}

    def popen(argv, **kw):
        seen.update(kw)
        return FakeProc(argv)

    run_dir = tmp_path / "runs" / "r5"
    run_dir.mkdir(parents=True)
    ev = EvaluatorProcess.for_run("r5", TimingTier.PAUSE, run_dir, popen=popen)
    assert ev.start()
    assert seen["stderr"] is not subprocess.PIPE and hasattr(seen["stderr"], "write")
    assert ev.stderr_file == run_dir.parent / "r5.evaluator.stderr"  # outside the agent's run dir
    ev.stop(timeout_s=1.0)
    assert seen["stderr"].closed


def _real_child(code: str):
    def popen(argv, **kw):
        return subprocess.Popen([sys.executable, "-c", code], **kw)

    return popen


def test_a_chatty_child_never_blocks_and_its_tail_is_kept(tmp_path):
    run_dir = tmp_path / "runs" / "r6"
    run_dir.mkdir(parents=True)
    # 300 KiB to stderr (well past a pipe buffer), then exit 4
    ev = EvaluatorProcess.for_run("r6", TimingTier.PAUSE, run_dir, popen=_real_child("import sys; sys.stderr.write('x' * 300000 + 'END'); sys.exit(4)"))
    assert ev.start()
    assert ev.stop(timeout_s=30.0) == 4
    assert ev.error is not None and ev.error.endswith("END") and "killed" not in ev.error
    assert "evaluator exit 4" in ev.status_note()


def test_an_evaluator_that_exits_at_once_refuses_or_is_not_configured(tmp_path):
    import time

    from rsg.core.errors import NotConfigured, RulesetViolation

    run_dir = tmp_path / "runs" / "r7"
    run_dir.mkdir(parents=True)
    ev = EvaluatorProcess.for_run("r7", TimingTier.PAUSE, run_dir, popen=_real_child("import sys; print('rsg.eval during: OSError: boom', file=sys.stderr); sys.exit(4)"))
    assert ev.start()
    deadline = time.monotonic() + 30
    while ev.exited() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    err = ev.early_exit_error()
    assert isinstance(err, RulesetViolation) and "boom" in str(err)
    ev2 = EvaluatorProcess.for_run("r8", TimingTier.PAUSE, run_dir, popen=_real_child("import sys; print('rsg.eval during: NotConfigured: set eval.state_output_path', file=sys.stderr); sys.exit(4)"))
    assert ev2.start()
    ev2.process.wait(timeout=30)
    err2 = ev2.early_exit_error()
    assert isinstance(err2, NotConfigured) and err2.component == "eval.during"
    running = EvaluatorProcess.for_run("r9", TimingTier.PAUSE, run_dir, popen=_real_child("import time; time.sleep(30)"))
    assert running.start()
    try:
        assert running.early_exit_error() is None
    finally:
        running.process.kill()
        running.stop(timeout_s=5.0)


# --- rsg selftest: the body is always stopped, the exit code is the start gate's -----------------------------------


class _FakePixelBody:
    def __init__(self):
        self.started = self.stopped = False

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True


@pytest.mark.parametrize("boom", [RuntimeError("capture died"), None])
async def test_selftest_stops_the_body_and_uses_the_start_gate(monkeypatch, boom):
    import rsg.bodies.pixel as pixel
    import rsg.bodies.pixel.selftest as pst
    from rsg.runner.selftest import EXIT_FAIL, run_selftest

    body = _FakePixelBody()
    monkeypatch.setattr(pixel, "build_pixel_body", lambda *a, **kw: body)
    seen = {}

    class FakeSelfTest:
        def __init__(self, b, settings, ruleset, **kw):
            seen["pause"] = kw["pause"]

        async def run(self, phase):
            if boom is not None:
                raise boom
            return "report"

    monkeypatch.setattr(pst, "PixelSelfTest", FakeSelfTest)
    monkeypatch.setattr(pst, "summarise", lambda reports, ruleset, facts: "summary says PASSED")
    monkeypatch.setattr(pst, "selftest_problems", lambda reports, ruleset, facts: ["pause: not checked"])
    code, text = await run_selftest(Settings.load(env={}), machine_id="test-machine")
    assert body.started and body.stopped
    assert seen["pause"].variant.value == "esc_menu"  # V20 unvalidated: the Esc menu, as run_agent decides
    assert code == EXIT_FAIL  # an exception, or the start gate's problems, never a pass
    if boom is not None:
        assert "capture died" in text


def test_exit_codes():
    from rsg.core.records import AttemptOutcome
    from rsg.runner.wiring import EXIT_COMPLETED, EXIT_ENDED, EXIT_NOT_CONFIGURED, EXIT_REFUSED, EXIT_UNVERIFIED, RunResult, exit_code_for

    def r(outcome, **kw):
        return RunResult(run_id="x", run_dir=Path("."), outcome=outcome, attempt=None, manifest=None, **kw)  # type: ignore[arg-type]

    assert exit_code_for(r(AttemptOutcome.COMPLETED)) == EXIT_COMPLETED
    assert exit_code_for(r(AttemptOutcome.COMPLETED, postrun=(0, "verified"))) == EXIT_COMPLETED
    assert exit_code_for(r(AttemptOutcome.COMPLETED, postrun=(1, "rejected"))) == EXIT_UNVERIFIED
    assert exit_code_for(r(AttemptOutcome.COMPLETED, postrun=(None, "evaluator_not_run"))) == EXIT_UNVERIFIED
    assert exit_code_for(r(AttemptOutcome.NOT_CONFIGURED)) == EXIT_NOT_CONFIGURED
    assert exit_code_for(r(AttemptOutcome.ABORTED_OPERATOR, refused=True)) == EXIT_REFUSED
    assert exit_code_for(r(AttemptOutcome.STALLED)) == EXIT_ENDED
