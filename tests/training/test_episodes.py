"""Episode dataset schema: round trip, validation, privileged separation, index and weighting."""

import json

import numpy as np
import pytest
from pydantic import ValidationError

from rsg.core.body import KeyState
from rsg.core.errors import ContractViolation
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.perception.detector.labels import DetectorLabel
from rsg.training.actions import PolicyAction
from rsg.training.episodes import (
    LABELS_FILE,
    MANIFEST_FILE,
    TEACHER_FILE,
    ActionSource,
    CursorSample,
    EpisodeIndex,
    EpisodeManifest,
    EpisodeReader,
    EpisodeSource,
    EpisodeStep,
    EpisodeWriter,
    SegmentSpan,
    SegmentTag,
    SegmentWeights,
    TeacherInfo,
    sample_steps,
    step_weights,
)
from rsg.training.teacher import TeacherEntity, TeacherState
from rsg.training.testing import make_manifest

W, H = 64, 36


def _px(i: int) -> np.ndarray:
    rng = np.random.default_rng(i)
    return rng.integers(0, 256, size=(H, W, 3), dtype=np.uint8)


def _teacher(i: int) -> TeacherState:
    return TeacherState(
        provenance=Provenance.STATE_LOS,
        tick=i,
        eye=(0.0, 65.0, 0.0),
        facing=(0.0, 0.0),
        entities=(TeacherEntity(ref=f"tref{i}", type_id="minecraft:blaze", pos=(0.0, 64.0, 5.0 + i)),),
    )


def _label(fid: int) -> DetectorLabel:
    return DetectorLabel(frame_id=fid, cls="entity.minecraft.blaze", bbox_px=(10, 5, 20, 30), image_size=(W, H), provenance=Provenance.STATE_LOS)


def _write(root, episode_id="ep-a", n=6, segments=((SegmentTag.BASTION, 2, 4),), **kw):
    m = make_manifest(episode_id, width=W, height=H, **kw)
    with EpisodeWriter(root, m) as w:
        for i in range(n):
            for tag, start, _end in segments:
                if i == start:
                    w.begin_segment(tag)
            for tag, _start, end in segments:
                if i == end:
                    w.end_segment(tag)
            a = PolicyAction(keys=KeyState(forward=i % 2 == 0), camera=(float(i), 0.0))
            w.add_step(
                pixels=_px(i),
                tick=100 + i,
                wall_s=i / 20,
                executed=a,
                executed_by=ActionSource.TEACHER,
                target=a,
                target_by=ActionSource.TEACHER,
                cursor_path=(CursorSample(dt_ms=0, x=1, y=2),) if i == 0 else (),
                teacher=_teacher(i),
                labels=[_label(i)] if i % 2 == 0 else [],
            )
    return root / episode_id


def test_round_trip(tmp_path):
    path = _write(tmp_path)
    r = EpisodeReader(path)
    m = r.manifest
    assert m.complete and m.n_steps == 6 and m.source is EpisodeSource.TEACHER_LOS
    assert m.segments == (SegmentSpan(tag=SegmentTag.BASTION, start_step=2, end_step=4),)
    steps = r.steps()
    assert [s.tick for s in steps] == list(range(100, 106))
    assert steps[3].executed.camera == (3.0, 0.0) and steps[0].cursor_path[0].x == 1
    assert np.array_equal(r.frame(4, verify=True), _px(4))  # PNG is lossless
    states = r.teacher_states()
    assert set(states) == set(range(6)) and states[2].entities[0].ref == "tref2"
    labels = r.labels()
    assert sorted(labels) == [0, 2, 4] and labels[2][0].provenance is Provenance.STATE_LOS
    assert r.validate() == []
    raw = json.loads((path / MANIFEST_FILE).read_text())
    assert raw["schema"] == "rsg-training/episode@1"
    assert EpisodeManifest.model_validate(raw) == m


def test_student_samples_never_carry_teacher_data(tmp_path):
    r = EpisodeReader(_write(tmp_path))
    samples = list(r.student_samples(history=2))
    assert len(samples) == 6
    s3 = samples[3]
    assert [a.camera[0] for a in s3.history] == [1.0, 2.0]
    assert s3.segments == frozenset({SegmentTag.BASTION})
    dumped = json.dumps([s.model_dump(mode="json") for s in samples])
    assert "provenance" not in dumped and "state_los" not in dumped and "tref" not in dumped and "entities" not in dumped
    assert list(r.student_samples())[0].history == ()


def test_validate_finds_tampering(tmp_path):
    path = _write(tmp_path)
    (path / "frames" / "00000001.png").write_bytes(b"not a png")
    (path / "frames" / "00000005.png").unlink()
    problems = EpisodeReader(path).validate()
    assert any("hash mismatch" in p for p in problems) and any("missing frame file" in p for p in problems)
    with (path / LABELS_FILE).open("a") as fh:
        fh.write(json.dumps(_label(77).model_dump(mode="json")) + "\n")
    assert any("labels for missing frame 77" in p for p in EpisodeReader(path).validate(verify_hashes=False))


def test_writer_checks(tmp_path):
    m = make_manifest("ep-b", width=W, height=H)
    w = EpisodeWriter(tmp_path, m)
    with pytest.raises(ValueError):
        w.add_step(pixels=np.zeros((H, W), np.uint8))
    with pytest.raises(ValueError):
        w.add_step(pixels=np.zeros((H, W, 3), np.float32))
    with pytest.raises(ValueError):
        w.add_step(pixels=_px(0), labels=[_label(5)])  # wrong frame id
    with pytest.raises(ValueError):
        w.add_step(labels=[_label(0)])  # labels need a frame
    w.add_step(pixels=_px(0), tick=10)
    with pytest.raises(ValueError):
        w.add_step(pixels=_px(1), tick=9)
    with pytest.raises(ValueError):
        w.add_step(pixels=_px(1), tick=11, frame_id=0)  # duplicate frame id
    with pytest.raises(ContractViolation):
        w.end_segment(SegmentTag.END)
    w.begin_segment(SegmentTag.END)
    with pytest.raises(ContractViolation):
        w.begin_segment(SegmentTag.END)
    w.close()
    with pytest.raises(ContractViolation):
        w.add_step()
    with pytest.raises(FileExistsError):
        EpisodeWriter(tmp_path, m)
    EpisodeWriter(tmp_path, m, overwrite=True).close()
    with pytest.raises(ContractViolation):
        EpisodeWriter(tmp_path, m.model_copy(update={"n_steps": 3}))


def test_aborted_episode_is_incomplete(tmp_path):
    with pytest.raises(RuntimeError):
        with EpisodeWriter(tmp_path, make_manifest("ep-x", width=W, height=H)) as w:
            w.add_step(pixels=_px(0))
            raise RuntimeError("crash")
    with pytest.raises(ValueError, match="incomplete"):
        EpisodeReader(tmp_path / "ep-x")
    r = EpisodeReader(tmp_path / "ep-x", allow_incomplete=True)
    assert not r.manifest.complete and len(r) == 1
    with pytest.raises(FileNotFoundError):
        EpisodeReader(tmp_path / "nothing")


def test_ruleset_recordings_hold_no_privileged_data(tmp_path):
    with pytest.raises(ValidationError):
        make_manifest("ep-r", run_mode=RunMode.RULESET_PAUSE, source=EpisodeSource.TEACHER_LOS)
    m = make_manifest("ep-r", run_mode=RunMode.RULESET_PAUSE, source=EpisodeSource.STUDENT_ROLLOUT, width=W, height=H)
    assert not m.privileged_allowed
    with EpisodeWriter(tmp_path, m) as w:
        with pytest.raises(ContractViolation):
            w.add_step(pixels=_px(0), teacher=_teacher(0))
        with pytest.raises(ContractViolation):
            w.add_step(pixels=_px(0), labels=[_label(0)])
        w.add_step(pixels=_px(0), executed=PolicyAction(), executed_by=ActionSource.STUDENT)
    path = tmp_path / "ep-r"
    assert not (path / TEACHER_FILE).exists() and not (path / LABELS_FILE).exists()
    assert EpisodeReader(path).validate() == []
    (path / TEACHER_FILE).write_text(json.dumps({"index": 0, "state": _teacher(0).model_dump(mode="json")}) + "\n")
    assert any("ruleset-run recording" in p for p in EpisodeReader(path).validate())


def test_manifest_rules():
    with pytest.raises(ValidationError):
        make_manifest("Bad Id")
    with pytest.raises(ValidationError):
        make_manifest("ep", game_version="1.16.5")
    with pytest.raises(ValidationError):
        make_manifest("ep", source=EpisodeSource.TEACHER_LOS, teacher=TeacherInfo(name="t", los_restricted=False))
    with pytest.raises(ValidationError):
        make_manifest("ep", source=EpisodeSource.DAGGER, dagger_iteration=None)
    with pytest.raises(ValidationError):
        make_manifest("ep", source=EpisodeSource.TEACHER_PRIVILEGED, teacher=None)
    with pytest.raises(ValidationError):
        SegmentSpan(tag=SegmentTag.END, start_step=3, end_step=3)
    with pytest.raises(ValidationError):
        EpisodeStep(index=0, executed=PolicyAction())  # executed without its source
    with pytest.raises(ValidationError):
        EpisodeStep(index=0, target_confidence=0.5)


def test_index_filters_and_weighted_sampling(tmp_path):
    _write(tmp_path, "ep-a", n=10, segments=((SegmentTag.BASTION, 0, 5),))
    _write(tmp_path, "ep-b", n=10, segments=(), source=EpisodeSource.TEACHER_PRIVILEGED, scenario_id="spawn.structureless")
    with EpisodeWriter(tmp_path, make_manifest("ep-c", width=W, height=H)) as w:
        w.add_step(pixels=_px(0))  # a frame with no target
    (tmp_path / "junk").mkdir()
    (tmp_path / "junk" / MANIFEST_FILE).write_text("{}")
    idx = EpisodeIndex([tmp_path])
    assert len(idx) == 3 and len(idx.skipped) == 1
    assert [r.episode_id for r in idx.filter(segments=[SegmentTag.BASTION])] == ["ep-a"]
    assert [r.episode_id for r in idx.filter(sources=[EpisodeSource.TEACHER_PRIVILEGED])] == ["ep-b"]
    assert [r.episode_id for r in idx.filter(scenario_ids=["spawn.structureless"])] == ["ep-b"]
    weights = SegmentWeights()
    ra = idx.filter(segments=[SegmentTag.BASTION])[0]
    assert step_weights(ra, weights).tolist() == [3.0] * 5 + [1.0] * 5
    assert step_weights(idx.filter(scenario_ids=None)[2], weights).tolist() == [0.0]  # no target
    draws = sample_steps(idx.readers, weights, 20_000, np.random.default_rng(1))
    bastion = sum(1 for eid, i in draws if eid == "ep-a" and i < 5)
    plain_a = sum(1 for eid, i in draws if eid == "ep-a" and i >= 5)
    assert bastion / plain_a == pytest.approx(3.0, rel=0.08)
    assert sample_steps([], weights, 5, np.random.default_rng(0)) == []
    with pytest.raises(ValidationError):
        SegmentWeights(weights={SegmentTag.END: -1.0})


def test_labelled_flag_and_per_frame_geometry(tmp_path):
    m = make_manifest("ep-geo", width=W, height=H, client_settings_key="abc123")
    with EpisodeWriter(tmp_path, m) as w:
        w.add_step(pixels=_px(0), labels=[_label(0)])  # labels imply labelled
        w.add_step(pixels=_px(1), labelled=True)  # an explicit negative
        w.add_step(pixels=_px(2))  # unlabelled
        narrow = DetectorLabel(frame_id=3, cls="entity.minecraft.blaze", bbox_px=(1, 1, 9, 9), image_size=(W, H),
                               provenance=Provenance.PRIVILEGED, vfov_deg=30.0)
        with pytest.raises(ValueError):  # projected at FOV 30 but recorded as the episode's FOV 70
            w.add_step(pixels=_px(3), labels=[narrow])
        w.add_step(pixels=_px(3), labels=[narrow], vfov_deg=30.0, gui_scale=3)
        with pytest.raises(ValueError):
            w.add_step(pixels=_px(4), labels=[_label(4)], labelled=False)
        with pytest.raises(ValueError):
            w.add_step(labelled=True)  # nothing to label
    r = EpisodeReader(tmp_path / "ep-geo")
    assert r.validate() == []
    assert r.labelled_frames() == frozenset({0, 1, 3})
    steps = r.steps()
    assert steps[0].frame.vfov_deg is None and r.camera_for(0).vfov_deg == 70.0
    assert steps[3].frame.vfov_deg == 30.0 and steps[3].frame.gui_scale == 3 and r.camera_for(3).vfov_deg == 30.0
    assert r.manifest.client_settings_key == "abc123"
    with pytest.raises(ValidationError):
        EpisodeStep(index=0, labelled=True)  # a labelled step needs a frame
    # labels on a frame not marked labelled are flagged
    lines = (tmp_path / "ep-geo" / "steps.jsonl").read_text().splitlines()
    first = json.loads(lines[0])
    first["labelled"] = False
    (tmp_path / "ep-geo" / "steps.jsonl").write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n")
    assert any("not marked labelled" in p for p in EpisodeReader(tmp_path / "ep-geo").validate())


def test_index_filters_by_client_settings(tmp_path):
    for eid, key in (("ep-k1", "key-1"), ("ep-k2", "key-2"), ("ep-k0", None)):
        with EpisodeWriter(tmp_path, make_manifest(eid, width=W, height=H, client_settings_key=key)) as w:
            w.add_step(pixels=_px(0))
    idx = EpisodeIndex([tmp_path])
    assert [r.episode_id for r in idx.filter(client_settings_keys=["key-1"])] == ["ep-k1"]
    assert len(idx.filter()) == 3


def test_ruleset_recordings_cannot_mark_frames_labelled(tmp_path):
    m = make_manifest("ep-rl", run_mode=RunMode.RULESET_PAUSE, source=EpisodeSource.STUDENT_ROLLOUT, width=W, height=H)
    with EpisodeWriter(tmp_path, m) as w:
        with pytest.raises(ContractViolation):
            w.add_step(pixels=_px(0), labelled=True)
