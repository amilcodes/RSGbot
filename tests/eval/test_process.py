"""The evaluator processes: during-run loop, post-run verification end to end, and the real child process."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rsg.core.config import Settings
from rsg.core.errors import RulesetViolation
from rsg.core.records import source_tree_hash
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier
from rsg.eval.evaluator import EvaluatorSession, SinkReader, WriteOnlyResultSink, verify_sink_chain
from rsg.eval.process import (
    EXIT_ERROR,
    EXIT_REJECTED,
    EXIT_SINK_TAMPERED,
    EXIT_UNVERIFIABLE,
    evaluate_postrun,
    evaluator_command,
    evaluator_ruleset,
    main,
    postrun_command,
    postrun_ruleset,
    run_during,
)
from rsg.eval.testing import RunLogBuilder, SyntheticWorld, death, make_attempt, make_manifest
from rsg.eval.verify_run import VerifyPolicy

ROOT = Path(__file__).resolve().parents[2]
RUN = "run-7"
IGT = 3000.0


def settings_for(tmp_path: Path) -> Settings:
    s = Settings()
    s.paths.eval_sink_dir = tmp_path / "sink"
    s.eval.state_output_path = tmp_path / "wpstateout.txt"
    s.eval.speedrunigt_records_dir = tmp_path / "records"
    return s


async def test_run_during_loop_until_stop(tmp_path):
    s = settings_for(tmp_path)
    (tmp_path / "records").mkdir()
    (tmp_path / "wpstateout.txt").write_text("inworld,unpaused")
    session = EvaluatorSession.from_settings(s, evaluator_ruleset(RUN, TimingTier.PAUSE), RUN)
    polls = {"n": 0}

    def stop() -> bool:
        polls["n"] += 1
        if polls["n"] == 3:
            (tmp_path / "wpstateout.txt").write_text("inworld,paused")
        return polls["n"] > 5

    report = await run_during(session, stop=stop, poll_s=0.0)
    assert report.termination_reason == "stop_requested" and report.timeline.pause_count == 1
    ticks = iter(range(100))
    session2 = EvaluatorSession.from_settings(s, evaluator_ruleset("run-8", TimingTier.PAUSE), "run-8")
    rep2 = await run_during(session2, stop=lambda: False, poll_s=0.0, max_seconds=3, clock=lambda: float(next(ticks)))
    assert rep2.termination_reason == "max_seconds"


def write_run_dir(tmp_path: Path, rs: Ruleset, *, deaths_in_log=("pearls",)) -> Path:
    run_dir = tmp_path / "runs" / RUN
    run_dir.mkdir(parents=True)
    manifest = make_manifest(RUN, rs, source_hash=source_tree_hash(tmp_path / "src"))
    (run_dir / "manifest.json").write_text(manifest.model_dump_json())
    att = make_attempt(RUN, igt_s=IGT, verified=None, deaths=[death(p) for p in deaths_in_log], source_hash=manifest.source_hash)
    (run_dir / "attempt.json").write_text(att.model_dump_json())
    RunLogBuilder(RUN).full_run(rs.ruleset_hash(), IGT, deaths=deaths_in_log).write(run_dir / "events.jsonl")
    (run_dir / "RULESET.md").write_text(rs.declaration_markdown())
    return run_dir


CONFIG_HASH = "c" * 64  # make_manifest's default


def write_sink_report(s: Settings, rs_during: Ruleset, run_dir: Path, *, run_id: str = RUN) -> Path:
    sink = WriteOnlyResultSink(s.paths.eval_sink_dir, run_id, rs_during.require(Channel.RESULT_SINK_WRITE))
    from rsg.eval.evaluator import EvaluatorReport, SpeedRunIgtRecord, StateTimelineSummary

    guards = {"mode": "ruleset_pause", "role": "evaluator", "fs_guard_roots": [str(run_dir)], "locked": True}
    tl = StateTimelineSummary(samples=10, transitions=2, first_inworld_wall=0.0, last_wall=IGT, pause_count=0, paused_seconds=0.0, inworld_seconds=IGT, world_exits=0, unknown_seconds=0.0, states_seen=("inworld_unpaused",))
    sink.append("evaluator_started", {"run_id": run_id, "guards": guards})
    sink.append(
        "evaluator_report",
        EvaluatorReport(
            run_id=run_id,
            mode="ruleset_pause",
            ruleset_hash=rs_during.ruleset_hash(),
            started_wall=0,
            ended_wall=IGT,
            termination_reason="stop_requested",
            timeline=tl,
            igt_record=SpeedRunIgtRecord(final_igt_ms=int(IGT * 1000), final_rta_ms=int(IGT * 1000), is_completed=True, mc_version="1.16.1"),
            video=None,
            guards=guards,
        ),
    )
    return sink.path


def full_setup(tmp_path: Path) -> tuple[Settings, Path, Path]:
    (tmp_path / "src" / "rsg").mkdir(parents=True)
    (tmp_path / "src" / "rsg" / "a.py").write_text("x = 1\n")
    rs_agent = Ruleset.ruleset_run(TimingTier.PAUSE, run_id=RUN)
    run_dir = write_run_dir(tmp_path, rs_agent)
    world = SyntheticWorld(tmp_path / "world", seed=777).completed_run(deaths=1, play_ticks=int(IGT * 20), created="2026-10-04 12:30:00 +0000")
    world.write()
    s = settings_for(tmp_path)
    write_sink_report(s, evaluator_ruleset(RUN, TimingTier.PAUSE), run_dir)
    return s, run_dir, world.root


async def test_evaluate_postrun_end_to_end(tmp_path):
    s, run_dir, world_root = full_setup(tmp_path)
    s.eval.video_dir = tmp_path / "video"  # configured but empty: video unavailable
    res = await evaluate_postrun(s, postrun_ruleset(RUN), run_dir=run_dir, world_dir=world_root, source_root=tmp_path / "src", declaration_path=run_dir / "RULESET.md", expected_config_hash=CONFIG_HASH)
    rep = res.report
    assert rep.failures == [], rep.failures
    assert [c.id for c in rep.unavailable_required] == ["video_full_duration"]
    assert rep.verified is None  # everything agrees, but no video: unverifiable, never "verified"
    assert res.attempt.seed == "777" and res.attempt.timing.igt_source == "speedrunigt_record"
    records = SinkReader(s.paths.eval_sink_dir, RUN, postrun_ruleset(RUN).require(Channel.RUN_LOG_READ)).read()
    assert [r.kind for r in records][-2:] == ["postrun_verification", "evaluated_attempt"]
    # with the video requirement relaxed by policy the same evidence verifies
    res2 = await evaluate_postrun(
        s, postrun_ruleset(RUN), run_dir=run_dir, world_dir=world_root, source_root=tmp_path / "src", declaration_path=run_dir / "RULESET.md", expected_config_hash=CONFIG_HASH, policy=VerifyPolicy(require_video=False), write_sink=False
    )
    assert res2.report.verified is True, res2.report.failures + res2.report.unavailable_required
    assert res2.report.by_id("evaluator_isolation").status.value == "pass" and res2.report.by_id("default_worldgen").status.value == "pass"
    # another config is caught
    res_cfg = await evaluate_postrun(s, postrun_ruleset(RUN), run_dir=run_dir, world_dir=world_root, source_root=tmp_path / "src", declaration_path=run_dir / "RULESET.md", expected_config_hash="e" * 64, policy=VerifyPolicy(require_video=False), write_sink=False)
    assert res_cfg.report.verified is False and res_cfg.report.by_id("config_hash").status.value == "fail"
    # a changed source tree is caught
    (tmp_path / "src" / "rsg" / "a.py").write_text("x = 2\n")
    res3 = await evaluate_postrun(s, postrun_ruleset(RUN), run_dir=run_dir, world_dir=world_root, source_root=tmp_path / "src", write_sink=False)
    assert res3.report.verified is False and res3.report.by_id("source_unchanged").status.value == "fail"


async def test_postrun_verifies_its_own_run_not_the_one_the_agent_names(tmp_path):
    """attempt.json / manifest.json name run-7, but the evaluator was started for run-Y."""
    s, run_dir, world_root = full_setup(tmp_path)
    write_sink_report(s, evaluator_ruleset("run-Y", TimingTier.PAUSE), run_dir, run_id="run-Y")
    res = await evaluate_postrun(
        s, postrun_ruleset("run-Y"), run_dir=run_dir, world_dir=world_root, source_root=tmp_path / "src", declaration_path=run_dir / "RULESET.md", expected_config_hash=CONFIG_HASH, policy=VerifyPolicy(require_video=False)
    )
    assert res.report.run_id == "run-Y" and res.report.verified is False
    assert res.report.by_id("run_id_matches_evaluator").status.value == "fail"
    assert res.verdict_file.endswith("run-Y/sink.jsonl")  # never written into run-7's sink
    records = SinkReader(s.paths.eval_sink_dir, RUN, postrun_ruleset(RUN).require(Channel.RUN_LOG_READ)).read()
    assert [r.kind for r in records] == ["evaluator_started", "evaluator_report"]
    with pytest.raises(RulesetViolation):
        await evaluate_postrun(s, postrun_ruleset("unassigned"), run_dir=run_dir, world_dir=None)


async def test_sink_naming_another_run_is_rejected(tmp_path):
    s, run_dir, world_root = full_setup(tmp_path)
    sink = WriteOnlyResultSink(s.paths.eval_sink_dir, "run-Z", evaluator_ruleset("run-Z", TimingTier.PAUSE).require(Channel.RESULT_SINK_WRITE))
    sink.append("evaluator_started", {"run_id": RUN})  # a well-chained sink whose evaluator ran for another run
    res = await evaluate_postrun(s, postrun_ruleset("run-Z"), run_dir=run_dir, world_dir=world_root, write_sink=False)
    assert res.sink_tampered and any("evaluator_started names" in p for p in res.sink_problems)


async def test_tampered_sink_is_never_appended_to(tmp_path):
    s, run_dir, world_root = full_setup(tmp_path)
    sink_path = s.paths.eval_sink_dir / RUN / "sink.jsonl"
    lines = sink_path.read_text().splitlines()
    doc = json.loads(lines[1])
    doc["payload"]["igt_record"]["final_igt_ms"] = 1
    sink_path.write_text("\n".join([lines[0], json.dumps(doc)]) + "\n")
    before = sink_path.read_text()
    res = await evaluate_postrun(s, postrun_ruleset(RUN), run_dir=run_dir, world_dir=world_root, expected_config_hash=CONFIG_HASH)
    assert res.sink_tampered and res.report.verified is False and res.report.by_id("evaluator_sink_chain").status.value == "fail"
    assert sink_path.read_text() == before and res.verdict_file.endswith("postrun.jsonl")


def test_main_exit_codes_tampered_error_and_config_hash(tmp_path, monkeypatch):
    s, run_dir, world_root = full_setup(tmp_path)
    monkeypatch.setenv("RSG_CONFIG", str(tmp_path / "absent.yaml"))
    monkeypatch.setenv("RSG__PATHS__EVAL_SINK_DIR", str(s.paths.eval_sink_dir))
    base = ["postrun", "--run-id", RUN, "--run-dir", str(run_dir), "--world-dir", str(world_root), "--source-root", str(tmp_path / "src"), "--declaration", str(run_dir / "RULESET.md")]
    assert main(base + ["--config-hash", CONFIG_HASH]) == EXIT_UNVERIFIABLE  # everything agrees; no video
    assert main(base + ["--config-hash", "e" * 64]) == EXIT_REJECTED  # the config hash reaches verify-run
    sink_path = s.paths.eval_sink_dir / RUN / "sink.jsonl"
    lines = sink_path.read_text().splitlines()
    doc = json.loads(lines[0])
    doc["payload"]["run_id"] = "edited"
    sink_path.write_text("\n".join([json.dumps(doc), *lines[1:]]) + "\n")
    assert main(base + ["--config-hash", CONFIG_HASH]) == EXIT_SINK_TAMPERED

    async def boom(*a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr("rsg.eval.process.evaluate_postrun", boom)
    assert main(base) == EXIT_ERROR


async def test_evaluate_postrun_detects_unlogged_death_and_missing_sink(tmp_path):
    (tmp_path / "src").mkdir()
    rs_agent = Ruleset.ruleset_run(TimingTier.PAUSE, run_id=RUN)
    run_dir = write_run_dir(tmp_path, rs_agent, deaths_in_log=())
    world = SyntheticWorld(tmp_path / "world").completed_run(deaths=2)
    world.write()
    s = settings_for(tmp_path)
    res = await evaluate_postrun(s, postrun_ruleset(RUN), run_dir=run_dir, world_dir=world.root, write_sink=False)
    assert res.report.by_id("deaths_recorded").status.value == "fail" and res.report.verified is False
    assert "evaluator_sink" in res.unavailable and "speedrunigt" not in res.unavailable


async def test_evaluate_postrun_requires_postrun_role(tmp_path):
    with pytest.raises(RulesetViolation):
        await evaluate_postrun(Settings(), evaluator_ruleset(RUN, TimingTier.PAUSE), run_dir=tmp_path, world_dir=None)
    res = await evaluate_postrun(settings_for(tmp_path), postrun_ruleset(RUN), run_dir=tmp_path / "missing", world_dir=None, write_sink=False)
    assert res.report.verified is False and res.attempt is None and {"manifest", "attempt", "event_log", "world_files"} <= set(res.unavailable)


def test_commands():
    cmd = evaluator_command(RUN, TimingTier.REALTIME, "/tmp/stop", agent_run_log_dir="/tmp/runs/x")
    assert cmd[1:4] == ["-m", "rsg.eval", "during"] and "--agent-run-log-dir" in cmd and "realtime" in cmd
    with pytest.raises(TypeError):
        evaluator_command(RUN, TimingTier.PAUSE, "/tmp/stop")  # the run-log guard is mandatory
    with pytest.raises(RulesetViolation):
        evaluator_command(RUN, TimingTier.PAUSE, "/tmp/stop", agent_run_log_dir="")
    with pytest.raises(SystemExit):
        main(["during", "--run-id", RUN, "--stop-file", "/tmp/stop"])  # argparse refuses a missing --agent-run-log-dir
    cmd = postrun_command(RUN, "/r", "/w", source_root="/s", previous_seeds_file="/p", config_hash="c" * 64, declaration="/d/RULESET.md")
    assert cmd[3] == "postrun" and "--previous-seeds" in cmd and cmd[cmd.index("--config-hash") + 1] == "c" * 64 and "--declaration" in cmd
    assert postrun_ruleset(RUN).mode is RunMode.EVAL_POSTRUN
    assert evaluator_ruleset(RUN, TimingTier.PAUSE).role is ProcessRole.EVALUATOR


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("RSG")}
    env.update(
        RSG_CONFIG=str(tmp_path / "absent.yaml"),
        RSG__PATHS__EVAL_SINK_DIR=str(tmp_path / "sink"),
        RSG__EVAL__STATE_OUTPUT_PATH=str(tmp_path / "wpstateout.txt"),
        RSG__EVAL__SPEEDRUNIGT_RECORDS_DIR=str(tmp_path / "records"),
        PYTHONPATH=str(ROOT),
    )
    return env


@pytest.mark.subprocess_guard
def test_evaluator_child_process_with_guards(tmp_path):
    (tmp_path / "records").mkdir()
    (tmp_path / "wpstateout.txt").write_text("inworld,unpaused")
    agent_logs = tmp_path / "runs" / RUN
    agent_logs.mkdir(parents=True)
    (agent_logs / "events.jsonl").write_text("{}\n")
    stop = tmp_path / "stop"
    cmd = evaluator_command(RUN, TimingTier.PAUSE, stop, agent_run_log_dir=agent_logs, poll_s=0.05)
    proc = subprocess.Popen(cmd, cwd=ROOT, env=_env(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.time() + 20
        sink = tmp_path / "sink" / RUN / "sink.jsonl"
        while not sink.exists() and time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        (tmp_path / "wpstateout.txt").write_text("inworld,paused")
        time.sleep(0.3)
        (tmp_path / "records" / "r.json").write_text(json.dumps({"final_igt": 12_000, "is_completed": False}))
        stop.write_text("done")
        out, err = proc.communicate(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0, err.decode()
    records, problems = verify_sink_chain(sink.read_text().splitlines(), RUN)
    assert problems == []
    kinds = [r.kind for r in records]
    assert kinds[0] == "evaluator_started" and kinds[-1] == "evaluator_report"
    report = records[-1].payload
    assert report["timeline"]["pause_count"] == 1 and report["igt_record"]["final_igt_ms"] == 12_000
    assert report["guards"]["fs_guard_roots"] == [str(agent_logs)] and records[0].payload["guards"]["fs_guard_roots"] == [str(agent_logs)]
    assert out == b""  # results go to the sink; nothing is printed


@pytest.mark.subprocess_guard
def test_evaluator_child_cannot_read_agent_logs_or_import_agent(tmp_path):
    agent_logs = tmp_path / "runs" / RUN
    agent_logs.mkdir(parents=True)
    (agent_logs / "events.jsonl").write_text("{}\n")
    code = f"""
import sys
from rsg.core.ruleset import install_ruleset
from rsg.core.guards import install_process_guards
from rsg.core.errors import PrivilegedChannelForbidden
from rsg.core.ruleset import Channel
from rsg.eval.process import evaluator_ruleset
from rsg.core.ruleset import TimingTier
rs = evaluator_ruleset({RUN!r}, TimingTier.PAUSE)
install_ruleset(rs)
install_process_guards(rs, agent_run_log_dir={str(agent_logs)!r})
fails = []
try:
    open({str(agent_logs / 'events.jsonl')!r}).read(); fails.append('read log')
except PrivilegedChannelForbidden:
    pass
try:
    rs.require(Channel.RUN_LOG_READ); fails.append('token')
except PrivilegedChannelForbidden:
    pass
try:
    import rsg.strategist; fails.append('import strategist')
except ImportError:
    pass
try:
    import rsg.perception; fails.append('import perception')
except ImportError:
    pass
sys.exit(1 if fails else 0)
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=_env(tmp_path), capture_output=True, timeout=60)
    assert r.returncode == 0, (r.stdout.decode(), r.stderr.decode())


def test_main_postrun_exit_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("RSG_CONFIG", str(tmp_path / "absent.yaml"))
    monkeypatch.setenv("RSG__PATHS__EVAL_SINK_DIR", str(tmp_path / "sink"))
    (tmp_path / "seeds.txt").write_text("1\n2\n")
    code = main(["postrun", "--run-id", RUN, "--run-dir", str(tmp_path / "nothing"), "--previous-seeds", str(tmp_path / "seeds.txt")])
    assert code == 1  # missing artefacts: rejected
