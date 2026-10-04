"""The EVALUATOR role: State Output, SpeedRunIGT, the write-only sink, capability refusals."""

import json
import os

import pytest

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier
from rsg.eval.errors import SinkTampered
from rsg.eval.evaluator import (
    EvaluatorSession,
    GameState,
    ObsVideoHook,
    SinkReader,
    SpeedRunIgtRecordReader,
    StateOutputReader,
    StateTimeline,
    VideoProbe,
    WriteOnlyResultSink,
    evaluator_report_from_sink,
    obs_auth_string,
    obs_request,
    parse_speedrunigt_record,
    parse_state_output,
    verify_sink_chain,
)
from rsg.eval.logs import RunArtifactReader


def during(tier: TimingTier = TimingTier.PAUSE) -> Ruleset:
    return Ruleset.ruleset_run(tier, run_id="run-1", role=ProcessRole.EVALUATOR)


def postrun() -> Ruleset:
    return Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR, run_id="run-1")


class Clock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.mark.parametrize(
    "text,state,progress",
    [
        ("inworld,unpaused", GameState.INWORLD_UNPAUSED, None),
        ("inworld,paused\n", GameState.INWORLD_PAUSED, None),
        ("inworld,gamescreenopen", GameState.INWORLD_GAMESCREEN, None),
        ("generating,42", GameState.GENERATING, 42),
        ("previewing,7", GameState.PREVIEWING, 7),
        ("title", GameState.TITLE, None),
        ("wall", GameState.WALL, None),
        ("waiting", GameState.WAITING, None),
        ("inworld,dancing", GameState.UNKNOWN, None),
        ("", GameState.UNKNOWN, None),
        ("garbage", GameState.UNKNOWN, None),
    ],
)
def test_parse_state_output(text, state, progress):
    s = parse_state_output(text, 1.0)
    assert s.state is state and s.progress == progress
    assert parse_state_output(None, 1.0).state is GameState.UNKNOWN


def test_timeline_counts_pauses_and_world_exits():
    tl = StateTimeline()
    seq = [(0, "generating,10"), (5, "inworld,unpaused"), (6, "inworld,unpaused"), (10, "inworld,paused"), (14, "inworld,unpaused"), (20, "inworld,gamescreenopen"), (22, "inworld,paused"), (23, "inworld,unpaused"), (40, "title"), (45, "generating,0")]
    changes = [tl.observe(parse_state_output(t, w)) for w, t in seq]
    assert changes.count(False) == 1
    s = tl.summary(end_wall=50)
    assert s.pause_count == 2 and s.paused_seconds == pytest.approx(5.0)
    assert s.inworld_seconds == pytest.approx(35.0) and s.first_inworld_wall == 5
    assert s.world_exits == 1 and s.samples == len(seq)
    assert "inworld_paused" in s.states_seen


def test_state_reader(tmp_path):
    rs = during()
    f = tmp_path / "wpstateout.txt"
    r = StateOutputReader(f, rs.require(Channel.STATE_OUTPUT), wall=Clock(7.0))
    assert r.read().state is GameState.UNKNOWN  # missing file: unknown, never guessed
    f.write_text("inworld,paused")
    s = r.read()
    assert s.state is GameState.INWORLD_PAUSED and s.wall == 7.0
    with pytest.raises(NotConfigured):
        StateOutputReader.from_settings(Settings(), rs.require(Channel.STATE_OUTPUT))


def test_agent_can_never_hold_evaluator_channels():
    agent = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="run-1")
    for ch in (Channel.STATE_OUTPUT, Channel.SPEEDRUN_IGT_RECORD, Channel.RESULT_SINK_WRITE, Channel.RUN_LOG_READ, Channel.VIDEO_RECORD):
        with pytest.raises(PrivilegedChannelForbidden):
            agent.require(ch)


def test_speedrunigt_parse_and_latest(tmp_path):
    doc = {
        "final_igt": 3_600_123,
        "final_rta": 3_900_000,
        "retimed_igt": 3_600_123,
        "is_completed": True,
        "run_type": "random_seed",
        "mc_version": "1.16.1",
        "open_lan": None,
        "timelines": [{"name": "enter_nether", "igt": 600_000, "rta": 650_000}, {"name": "kill_dragon", "igt": 3_590_000}],
        "extra": {"x": 1},
    }
    rec = parse_speedrunigt_record(doc)
    assert rec.igt_seconds == pytest.approx(3600.123) and rec.rta_seconds == 3900.0 and rec.is_completed
    assert rec.timeline("enter_nether").rta_ms == 650_000 and rec.timeline("nope") is None
    assert rec.raw["extra"] == {"x": 1}
    alt = parse_speedrunigt_record({"timelines": {"enter_nether": {"igt": 5}, "enter_end": 9}, "final_igt": "bad", "is_completed": False})
    assert alt.timeline("enter_end").igt_ms == 9 and alt.final_igt_ms is None and alt.is_completed is False
    rs = during()
    d = tmp_path / "records"
    reader = SpeedRunIgtRecordReader(d, rs.require(Channel.SPEEDRUN_IGT_RECORD))
    assert reader.latest() is None
    d.mkdir()
    old, new = d / "old.json", d / "new.json"
    old.write_text(json.dumps({"final_igt": 1}))
    new.write_text(json.dumps(doc))
    (d / "broken.json").write_text("{")
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    os.utime(d / "broken.json", (3000, 3000))
    assert reader.latest().final_igt_ms == 3_600_123
    assert reader.latest(modified_after=2500) is None
    assert reader.read(old).final_igt_ms == 1
    with pytest.raises(NotConfigured):
        SpeedRunIgtRecordReader.from_settings(Settings(), rs.require(Channel.SPEEDRUN_IGT_RECORD))


def test_sink_is_append_only_and_hash_chained(tmp_path):
    rs = during()
    sink = WriteOnlyResultSink(tmp_path, "run-1", rs.require(Channel.RESULT_SINK_WRITE))
    assert not hasattr(sink, "read") and not hasattr(sink, "records")
    r1 = sink.append("a", {"x": 1})
    r2 = sink.append("b", {"y": [1, 2]})
    assert (r1.seq, r2.seq) == (1, 2)
    lines = sink.path.read_text().splitlines()
    recs, probs = verify_sink_chain(lines, "run-1")
    assert probs == [] and [r.kind for r in recs] == ["a", "b"] and recs[1].prev == r1.hash
    # reopening continues the chain
    sink2 = WriteOnlyResultSink(tmp_path, "run-1", rs.require(Channel.RESULT_SINK_WRITE))
    assert sink2.append("c", {}).seq == 3
    assert verify_sink_chain(sink.path.read_text().splitlines())[1] == []
    # tampering: edit a payload
    lines = sink.path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["payload"]["x"] = 2
    tampered = [json.dumps(rec)] + lines[1:]
    assert any("hash mismatch" in p for p in verify_sink_chain(tampered)[1])
    # deleting a line breaks the chain and the sequence
    probs = verify_sink_chain([lines[0], lines[2]])[1]
    assert any("chain broken" in p for p in probs) and any("seq" in p for p in probs)
    assert any("run id" in p for p in verify_sink_chain(lines, "other")[1])
    assert verify_sink_chain(["{nope"])[1]
    with pytest.raises(ValueError):
        WriteOnlyResultSink(tmp_path, "../escape", rs.require(Channel.RESULT_SINK_WRITE))


def test_sink_reader_only_post_run(tmp_path):
    with pytest.raises(PrivilegedChannelForbidden):
        during().require(Channel.RUN_LOG_READ)
    rs = postrun()
    WriteOnlyResultSink(tmp_path, "run-1", rs.require(Channel.RESULT_SINK_WRITE)).append("evaluator_report", {"bogus": True})
    reader = SinkReader(tmp_path, "run-1", rs.require(Channel.RUN_LOG_READ))
    assert reader.verify() == (True, [])
    with pytest.raises(Exception):
        evaluator_report_from_sink(reader.read())  # payload is not an EvaluatorReport
    missing = SinkReader(tmp_path, "run-2", rs.require(Channel.RUN_LOG_READ))
    assert missing.verify()[0] is False
    with pytest.raises(SinkTampered):
        missing.read()
    path = tmp_path / "run-1" / "sink.jsonl"
    path.write_text(path.read_text().replace("bogus", "bogux"))
    with pytest.raises(SinkTampered):
        reader.read()
    assert reader.read(strict=False)


def _settings(tmp_path, **eval_kw) -> Settings:
    s = Settings()
    s.paths.eval_sink_dir = tmp_path / "sink"
    for k, v in eval_kw.items():
        setattr(s.eval, k, v)
    return s


async def test_session_refuses_agent_log_reads_during_run(tmp_path):
    rs = during()
    clock = Clock()
    session = EvaluatorSession.from_settings(_settings(tmp_path), rs, "run-1", wall=clock)
    assert set(session.unavailable) == {"eval.state_output", "eval.speedrunigt", "eval.obs_video"}
    with pytest.raises(PrivilegedChannelForbidden):
        session.open_agent_log(tmp_path / "runs" / "run-1")
    with pytest.raises(PrivilegedChannelForbidden):
        RunArtifactReader(tmp_path, rs.require(Channel.RUN_LOG_READ))
    session.start()
    assert session.poll() is None  # no State Output configured: nothing sampled, nothing fabricated
    clock.t = 200.0
    report = await session.finalize("stop_requested")
    assert report.timeline is None and report.igt_record is None and report.video is None
    assert report.ended_wall == 200.0 and "eval.state_output" in report.unavailable
    with pytest.raises(RulesetViolation):
        await session.finalize("again")


async def test_session_post_run_may_open_logs(tmp_path):
    session = EvaluatorSession.from_settings(_settings(tmp_path), postrun(), "run-1")
    reader = session.open_agent_log(tmp_path)
    assert isinstance(reader, RunArtifactReader)


def test_session_requires_evaluator_role(tmp_path):
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    tok_rs = during()
    sink = WriteOnlyResultSink(tmp_path, "run-1", tok_rs.require(Channel.RESULT_SINK_WRITE))
    with pytest.raises(RulesetViolation):
        EvaluatorSession(rs, "run-1", sink)


async def test_session_full_cycle(tmp_path):
    rs = during()
    clock = Clock(1000.0)
    state = tmp_path / "wpstateout.txt"
    rec_dir = tmp_path / "records"
    rec_dir.mkdir()
    settings = _settings(tmp_path, state_output_path=state, speedrunigt_records_dir=rec_dir)
    session = EvaluatorSession.from_settings(settings, rs, "run-1", wall=clock)
    assert set(session.unavailable) == {"eval.obs_video"}
    session.start_wall = None
    session.start()
    await session.start_video()  # no OBS: no-op
    for t, text in [(1000, "generating,50"), (1010, "inworld,unpaused"), (1020, "inworld,paused"), (1030, "inworld,unpaused")]:
        clock.t = t
        state.write_text(text)
        session.poll()
    (rec_dir / "record.json").write_text(json.dumps({"final_igt": 30_000, "final_rta": 40_000, "is_completed": False}))
    clock.t = 1040.0
    session.started_wall = 0.0  # the record file's mtime is "now"; accept any record written after start
    report = await session.finalize("stop_requested")
    assert report.timeline.pause_count == 1 and report.timeline.paused_seconds == pytest.approx(10.0)
    assert report.igt_record.final_igt_ms == 30_000
    records = SinkReader(settings.paths.eval_sink_dir, "run-1", postrun().require(Channel.RUN_LOG_READ)).read()
    kinds = [r.kind for r in records]
    assert kinds[0] == "evaluator_started" and kinds.count("state") == 4 and kinds[-1] == "evaluator_report"
    assert evaluator_report_from_sink(records).igt_record.final_igt_ms == 30_000
    assert records[0].payload["ruleset_hash"] == rs.ruleset_hash()


async def test_obs_hook_placeholder_fails_closed():
    rs = during()
    hook = ObsVideoHook(None, rs.require(Channel.VIDEO_RECORD))
    with pytest.raises(NotConfigured):
        await hook.start()
    with pytest.raises(NotConfigured):
        await hook.stop()
    assert getattr(ObsVideoHook, "__rsg_placeholder__").component == "eval.obs_video"


def test_obs_protocol_helpers():
    # obs-websocket v5 documented algorithm, recomputed independently
    import base64
    import hashlib

    secret = base64.b64encode(hashlib.sha256(b"supersecretpassword" + b"lM1GncleQOaCu9lT1yeUZhFYnqhsLLP1G5lAGo3ixaI=").digest()).decode()
    expected = base64.b64encode(hashlib.sha256((secret + "+IxH4CnCiqpX1rM9scsNynZzbOe4KhDeYcTNS3PDaeY=").encode()).digest()).decode()
    assert obs_auth_string("supersecretpassword", "lM1GncleQOaCu9lT1yeUZhFYnqhsLLP1G5lAGo3ixaI=", "+IxH4CnCiqpX1rM9scsNynZzbOe4KhDeYcTNS3PDaeY=") == expected
    assert obs_request("StartRecord", "id1") == {"op": 6, "d": {"requestType": "StartRecord", "requestId": "id1"}}
    assert obs_request("X", "i", {"a": 1})["d"]["requestData"] == {"a": 1}


def test_video_probe(tmp_path):
    import numpy as np
    import cv2

    rs = postrun()
    probe = VideoProbe(rs.require(Channel.VIDEO_RECORD))
    path = tmp_path / "run-1.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 20.0, (32, 24))
    if not writer.isOpened():
        pytest.skip("MJPG writer unavailable in this OpenCV build")
    for i in range(40):
        writer.write(np.full((24, 32, 3), i * 5 % 255, dtype=np.uint8))
    writer.release()
    res = probe.probe(path)
    assert res is not None and res.duration_s == pytest.approx(2.0, abs=0.1) and res.frames == 40
    assert VideoProbe.find_recording(tmp_path, "run-1") == path
    assert VideoProbe.find_recording(tmp_path, "run-2") is None
    assert VideoProbe.find_recording(tmp_path / "nope", "run-1") is None
    assert probe.probe(tmp_path / "missing.avi") is None
    (tmp_path / "junk.avi").write_bytes(b"not a video")
    assert probe.probe(tmp_path / "junk.avi") is None


def test_unknown_glitch_inside_a_pause_is_one_pause(tmp_path):
    """wpstateout.txt is rewritten in place: an empty read between two paused samples is not a new pause."""
    rs = during()
    f = tmp_path / "wpstateout.txt"
    clock = Clock(0.0)
    reader = StateOutputReader(f, rs.require(Channel.STATE_OUTPUT), wall=clock)
    tl = StateTimeline()
    for t, text in [(0, "inworld,unpaused"), (10, "inworld,paused"), (11, ""), (12, "inworld,paused"), (20, "inworld,unpaused")]:
        clock.t = float(t)
        f.write_text(text)
        tl.observe(reader.read())
    clock.t = 25.0
    f.unlink()  # unreadable at the end: still no change point
    tl.observe(reader.read())
    s = tl.summary(end_wall=30.0)
    assert s.pause_count == 1 and s.paused_seconds == pytest.approx(10.0)  # the glitch keeps the paused state
    assert s.unknown_seconds == pytest.approx(1.0 + 5.0) and "unknown" in s.states_seen
    assert s.inworld_seconds == pytest.approx(30.0)


def test_world_load_pause_is_not_a_thinking_pause():
    tl = StateTimeline()
    for w, text in [(0, "generating,50"), (5, "inworld,paused"), (8, "inworld,unpaused"), (20, "inworld,paused"), (24, "inworld,unpaused")]:
        tl.observe(parse_state_output(text, w))
    s = tl.summary(end_wall=30)
    assert s.load_pauses == 1 and s.load_paused_seconds == pytest.approx(3.0)
    assert s.pause_count == 1 and s.paused_seconds == pytest.approx(4.0)


class _FailingVideo:
    """Stands in for ObsVideoHook: start / stop raise or hang."""

    def __init__(self, start_exc: BaseException | None = None, stop_exc: BaseException | None = None, hang: bool = False) -> None:
        self.start_exc, self.stop_exc, self.hang = start_exc, stop_exc, hang

    async def start(self):
        import asyncio

        if self.hang:
            await asyncio.sleep(3600)
        if self.start_exc:
            raise self.start_exc
        from rsg.eval.evaluator import VideoRecordInfo

        return VideoRecordInfo(started_wall=1.0)

    async def stop(self):
        if self.stop_exc:
            raise self.stop_exc
        from rsg.eval.evaluator import VideoRecordInfo

        return VideoRecordInfo(started_wall=1.0, stopped_wall=2.0, output_path="/v/run-1.mkv")


@pytest.mark.parametrize(
    "video,expect",
    [
        (_FailingVideo(start_exc=ConnectionRefusedError(61, "Connection refused")), "ConnectionRefusedError"),
        (_FailingVideo(start_exc=KeyError("salt")), "KeyError"),
        (_FailingVideo(hang=True), "TimeoutError"),
        (_FailingVideo(stop_exc=OSError("pipe closed")), "OSError"),
    ],
)
async def test_obs_failure_never_loses_the_report(tmp_path, video, expect):
    rs = during()
    state = tmp_path / "wpstateout.txt"
    state.write_text("inworld,unpaused")
    rec_dir = tmp_path / "records"
    rec_dir.mkdir()
    settings = _settings(tmp_path, state_output_path=state, speedrunigt_records_dir=rec_dir)
    sink = WriteOnlyResultSink.from_settings(settings, "run-1", rs.require(Channel.RESULT_SINK_WRITE))
    session = EvaluatorSession(
        rs,
        "run-1",
        sink,
        state_reader=StateOutputReader(state, rs.require(Channel.STATE_OUTPUT)),
        video=video,  # type: ignore[arg-type]
        video_timeout_s=0.05,
        guards={"fs_guard_roots": ["/runs/run-1"]},
    )
    session.start()
    await session.start_video()
    session.poll()
    report = await session.finalize("stop_requested")
    assert expect in report.unavailable["eval.obs_video"] and report.video is None
    assert report.timeline is not None and report.guards == {"fs_guard_roots": ["/runs/run-1"]}
    records = SinkReader(settings.paths.eval_sink_dir, "run-1", postrun().require(Channel.RUN_LOG_READ)).read()
    assert records[-1].kind == "evaluator_report" and records[0].payload["guards"]["fs_guard_roots"] == ["/runs/run-1"]


async def test_obs_hook_request_is_bounded(monkeypatch):
    import asyncio

    rs = during()
    hook = ObsVideoHook("ws://127.0.0.1:1", rs.require(Channel.VIDEO_RECORD), timeout_s=0.05)

    async def hang(url, request_type):
        await asyncio.sleep(3600)

    monkeypatch.setattr(hook, "_exchange", hang)
    with pytest.raises(asyncio.TimeoutError):
        await hook.start()


def test_sink_alternate_file_name(tmp_path):
    rs = during()
    a = WriteOnlyResultSink(tmp_path, "run-1", rs.require(Channel.RESULT_SINK_WRITE), file_name="postrun.jsonl")
    a.append("x", {"k": 1})
    assert a.path.name == "postrun.jsonl" and not (tmp_path / "run-1" / "sink.jsonl").exists()
    with pytest.raises(ValueError):
        WriteOnlyResultSink(tmp_path, "run-1", rs.require(Channel.RESULT_SINK_WRITE), file_name="../x")
    reader = SinkReader(tmp_path, "run-1", postrun().require(Channel.RUN_LOG_READ), file_name="postrun.jsonl")
    assert [r.kind for r in reader.read()] == ["x"]
