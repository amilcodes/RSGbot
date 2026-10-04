"""Label sources (session and file), fail-closed error mapping, clock sync and frame alignment."""

import asyncio
import json

import pytest

from rsg.core.errors import CapabilityError, NotConfigured, PrivilegedChannelForbidden, Unavailable
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode
from rsg.training.label_source import (
    CaptureRecord,
    ClockSample,
    ClockSync,
    FrameAligner,
    JsonlLabelSource,
    LabelSource,
    OracleLabelSource,
    OracleSession,
    collect,
    iter_label_frames,
    labels_for_captures,
    render_interval_s,
    sync_clock,
)
from rsg.training.practice_labels import PracticeLabelFrame
from rsg.training.testing import FakeOracleSession, OracleError, practice_label_message, training_ruleset
from rsg.training.training_mode import TrainingMode

BOX = {"cls": "entity:minecraft:piglin", "uuid": "p1", "bbox": [100, 100, 200, 300], "bbox_clipped": [100, 100, 200, 300], "vis": 1.0, "depth": 8.0}


def _labels_token():
    return TrainingMode(training_ruleset()).token(Channel.TEACHER_LABELS)


async def test_oracle_label_source_subscribes_and_streams():
    pushes = [{"type": "push", "ch": "labels", "seq": i + 1, "msg": practice_label_message(10 + i, [BOX], dropped=i)} for i in range(3)]
    sess = FakeOracleSession({"labels.configure": lambda a: a}, {"labels": pushes})
    assert isinstance(sess, OracleSession)
    src = OracleLabelSource(sess, _labels_token(), configure={"every_n_frames": 2})
    assert isinstance(src, LabelSource)
    frames = [f async for f in iter_label_frames(src)]
    assert [f.frame for f in frames] == [10, 11, 12]
    assert sess.ops()[:2] == ["labels.configure", "subscribe"] and "labels" in sess.subscribed
    assert src.dropped_total == 3 and src.frames_read == 3
    await src.close()
    assert "labels" not in sess.subscribed


async def test_label_source_requires_teacher_labels_token():
    sess = FakeOracleSession()
    with pytest.raises(CapabilityError):
        OracleLabelSource(sess)
    with pytest.raises(CapabilityError):
        OracleLabelSource(sess, TrainingMode(training_ruleset()).token(Channel.FRAME))
    for rs in (Ruleset.ruleset_run(), Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT)):
        with pytest.raises(PrivilegedChannelForbidden):
            rs.require(Channel.TEACHER_LABELS)
    teacher = Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER)
    OracleLabelSource(sess, teacher.require(Channel.TEACHER_LABELS))  # the teacher role may stream labels


@pytest.mark.parametrize("code,exc", [("dev_mode_off", NotConfigured), ("ruleset_run", NotConfigured), ("not_implemented", NotConfigured), ("internal", Unavailable)])
async def test_gate_errors_fail_closed(code, exc):
    sess = FakeOracleSession({"labels.configure": OracleError(code)})
    src = OracleLabelSource(sess, _labels_token(), configure={"every_n_frames": 1})
    with pytest.raises(exc):
        await src.next_frame()


async def test_jsonl_source_reads_file_sink(tmp_path):
    p = tmp_path / "20261004-120000-123.jsonl"
    lines = [json.dumps(practice_label_message(i, [BOX])) for i in range(4)]
    p.write_text("\n".join(lines[:3]) + "\n\n" + lines[3][:40], encoding="utf-8")  # last line still being written
    src = JsonlLabelSource(p, _labels_token())
    frames = await collect(src)
    assert [f.frame for f in frames] == [0, 1, 2]
    await src.close()
    assert len(await collect(src, limit=2)) == 2
    bad = tmp_path / "bad.jsonl"
    bad.write_text(lines[0] + "\n{not json}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="bad.jsonl:2"):
        await JsonlLabelSource(bad, _labels_token()).next_frame()
    with pytest.raises(NotConfigured):
        JsonlLabelSource(tmp_path / "missing.jsonl", _labels_token())


async def test_jsonl_gap_lines_are_counted_not_fatal(tmp_path):
    p = tmp_path / "gappy.jsonl"
    p.write_text(
        json.dumps(practice_label_message(1, [BOX], dropped=2)) + "\n"
        + json.dumps({"schema": "labels-gap@1", "dropped": 5}) + "\n"
        + json.dumps(practice_label_message(9, [BOX])) + "\n",
        encoding="utf-8",
    )
    src = JsonlLabelSource(p, _labels_token())
    assert [f.frame for f in await collect(src)] == [1, 9]
    assert src.dropped_total == 7 and src.gaps == 1
    bad = tmp_path / "badgap.jsonl"
    bad.write_text(json.dumps({"schema": "labels-gap@1", "dropped": -1}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="badgap.jsonl:1"):
        await JsonlLabelSource(bad, _labels_token()).next_frame()


async def test_collect_stops_on_timeout():
    class Slow:
        source_id = "slow"

        async def next_frame(self, timeout_s=None):
            raise asyncio.TimeoutError

        async def close(self):
            return None

    assert await collect(Slow(), timeout_s=0.01) == []


def test_clock_sample_math_and_best_sample():
    s1 = ClockSample(t0_ns=1_000, remote_ns=10_500, t1_ns=2_000)  # rtt 1000, offset 9000
    s2 = ClockSample(t0_ns=5_000, remote_ns=14_100, t1_ns=5_200)  # rtt 200, offset 9000
    cs = ClockSync(samples=(s1, s2))
    assert cs.best is s2 and cs.offset_ns == pytest.approx(9_000) and cs.uncertainty_ns == 100
    assert cs.remote_to_local_s(9_000 + 2_000_000_000) == pytest.approx(2.0)
    with pytest.raises(ValueError):
        ClockSync(samples=())


async def test_sync_clock_round_trips():
    now = iter(range(0, 10_000, 100))
    sess = FakeOracleSession({"clock.sync": lambda a: {"t0_ns": a["t0_ns"], "mono_ns": a["t0_ns"] + 50 + 7_000, "wall_ms": 1}})
    cs = await sync_clock(sess, rounds=3, now_ns=lambda: next(now))
    assert len(cs.samples) == 3 and cs.offset_ns == pytest.approx(7_000)
    with pytest.raises(Unavailable):
        await sync_clock(FakeOracleSession({"clock.sync": {"wall_ms": 1}}), rounds=1)
    with pytest.raises(NotConfigured):
        await sync_clock(FakeOracleSession({"clock.sync": OracleError("dev_mode_off")}), rounds=1)
    with pytest.raises(ValueError):
        await sync_clock(sess, rounds=0)


def _lf(frame: int, mono_ns: int | None) -> PracticeLabelFrame:
    return PracticeLabelFrame.from_push(practice_label_message(frame, [BOX], mono_ns=mono_ns))


def test_aligner_matches_by_tag_then_time():
    clock = ClockSync(samples=(ClockSample(t0_ns=0, remote_ns=1_000_000_000, t1_ns=0),))  # remote = local + 1 s
    labels = [_lf(100, 1_000_000_000 + 0), _lf(101, 1_000_000_000 + 50_000_000), _lf(102, 1_000_000_000 + 100_000_000), _lf(103, None)]
    caps = [
        CaptureRecord(frame_id=1, wall_s=0.004),
        CaptureRecord(frame_id=2, wall_s=0.052, tag=None),
        CaptureRecord(frame_id=3, wall_s=0.5, tag=102),  # tag wins even though the time is far off
        CaptureRecord(frame_id=4, wall_s=0.2),
    ]
    out = FrameAligner(tolerance_s=0.02).align(caps, labels, clock)
    pairs = {a.capture_frame_id: (a.label_frame.frame, a.by_tag) for a in out}
    assert pairs == {1: (100, False), 2: (101, False), 3: (102, True)}
    dts = {a.capture_frame_id: a.dt_s for a in out}
    assert dts[1] == pytest.approx(0.004) and dts[3] is None
    # without a clock only tags match
    assert [a.capture_frame_id for a in FrameAligner().align(caps, labels)] == [3]


def test_aligner_is_one_to_one_and_refuses_ambiguous_captures():
    clock = ClockSync(samples=(ClockSample(t0_ns=0, remote_ns=0, t1_ns=0),))
    one = [_lf(1, 10_000_000)]
    caps = [CaptureRecord(frame_id=9, wall_s=0.012), CaptureRecord(frame_id=8, wall_s=0.011)]
    out = FrameAligner(tolerance_s=0.02).align(caps, one, clock)
    assert len(out) == 1 and out[0].capture_frame_id == 8  # nearest capture wins, the label is used once
    two = [_lf(1, 10_000_000), _lf(2, 12_000_000)]
    assert FrameAligner(tolerance_s=0.02).align([CaptureRecord(frame_id=9, wall_s=0.011)], two, clock) == []  # two candidates


def test_tolerance_follows_the_render_interval_not_the_tick():
    clock = ClockSync(samples=(ClockSample(t0_ns=0, remote_ns=0, t1_ns=0),))
    ns_per_frame = 16_666_667  # 60 fps
    labels = [_lf(100, 0), _lf(102, 2 * ns_per_frame)]  # frame 101 was not labelled
    assert render_interval_s(labels) == pytest.approx(1 / 60, rel=1e-6)
    assert FrameAligner().effective_tolerance_s(labels) == pytest.approx(1 / 120, rel=1e-6)
    shows_101 = CaptureRecord(frame_id=7, wall_s=ns_per_frame / 1e9)  # 16.7 ms from both neighbours
    assert FrameAligner().align([shows_101], labels, clock) == []  # the old 25 ms tolerance paired it with a wrong pose
    on_time = CaptureRecord(frame_id=8, wall_s=2 * ns_per_frame / 1e9 + 0.002)
    (a,) = FrameAligner().align([shows_101, on_time], labels, clock)
    assert a.capture_frame_id == 8 and a.label_frame.frame == 102 and a.vfov_deg == 70.0
    assert FrameAligner().align([on_time], [_lf(5, 0)], clock) == []  # one frame: no interval, no time matching
    assert FrameAligner(render_interval_s=1 / 30).effective_tolerance_s([]) == pytest.approx(1 / 60)
    tagged_elsewhere = CaptureRecord(frame_id=9, wall_s=0.0, tag=4242)  # a tagged capture never matches by time
    assert FrameAligner().align([tagged_elsewhere], labels, clock) == []


def test_labels_for_captures_converts_and_skips():
    clock = ClockSync(samples=(ClockSample(t0_ns=0, remote_ns=0, t1_ns=0),))
    labels = [_lf(1, 0), PracticeLabelFrame.from_push(practice_label_message(2, [BOX], mono_ns=50_000_000, paused=True))]
    caps = [CaptureRecord(frame_id=5, wall_s=0.0), CaptureRecord(frame_id=6, wall_s=0.05)]
    out = labels_for_captures(FrameAligner().align(caps, labels, clock), capture_size=(1280, 720))
    assert list(out) == [5]
    (lab,) = out[5]
    assert lab.frame_id == 5 and lab.bbox_px == pytest.approx((50, 50, 100, 150))
    unknown_vis = [_lf(1, 0), PracticeLabelFrame.from_push(practice_label_message(2, [dict(BOX, vis=None)], mono_ns=50_000_000))]
    assert list(labels_for_captures(FrameAligner().align(caps, unknown_vis, clock), capture_size=(1280, 720))) == [5]
    empty = [_lf(1, 0), PracticeLabelFrame.from_push(practice_label_message(2, [], mono_ns=50_000_000))]
    assert labels_for_captures(FrameAligner().align(caps, empty, clock), capture_size=(1280, 720))[6] == []  # a real negative
