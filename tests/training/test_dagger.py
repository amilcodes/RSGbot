"""DAgger: beta schedule, agreement, online collection in a stepped env, offline relabelling."""

import random

import numpy as np
import pytest

from rsg.core.body import KeyState
from rsg.core.errors import ContractViolation
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.testing import build_test_harness
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.labels import DetectorLabel
from rsg.training.actions import ActionSpace, PolicyAction
from rsg.training.dagger import (
    BetaSchedule,
    DaggerCollector,
    DaggerRelabeler,
    StudentPolicy,
    Teacher,
    aggregate_iterations,
    compare_actions,
    expected_teacher_fraction,
)
from rsg.training.episodes import ActionSource, EpisodeIndex, EpisodeReader, EpisodeSource, EpisodeWriter
from rsg.training.label_projection import LosFilter, VoxelOcclusion, los_filter
from rsg.training.teacher import TeacherEntity, TeacherState
from rsg.training.testing import CountingFrameSource, ManualSyncStepper, make_manifest, training_ruleset
from rsg.training.training_mode import TrainingMode

W, H = 64, 36
FORWARD = PolicyAction(keys=KeyState(forward=True), camera=(1.0, 0.0))


class ApproachTeacher:
    """Walks forward and turns right while it knows of a target entity; abstains otherwise."""

    name = "approach"

    def __init__(self, los_restricted: bool = True) -> None:
        self.los_restricted = los_restricted
        self.seen: list[TeacherState] = []

    def act(self, state: TeacherState) -> PolicyAction | None:
        self.seen.append(state)
        return FORWARD if state.entities else None


class IdleStudent:
    name = "idle"

    def __init__(self) -> None:
        self.inputs: list[tuple] = []

    def act(self, frame, observation, history):
        self.inputs.append((frame, observation, tuple(history)))
        return PolicyAction()


def _snapshot(tick: int) -> dict:
    return {
        "server_tick": tick,
        "player": {"pos": [0.5, 64.0, 0.5], "eye_pos": [0.5, 65.62, 0.5], "yaw": 0.0, "pitch": 0.0, "dimension": "minecraft:overworld"},
        "entities": [{"uuid": "target", "type": "minecraft:blaze", "pos": [0.5, 64.0, 8.0], "aabb": [0.2, 64.0, 7.7, 0.8, 65.8, 8.3]}],
    }


def test_protocols_and_beta_schedule():
    assert isinstance(ApproachTeacher(), Teacher) and isinstance(IdleStudent(), StudentPolicy)
    exp = BetaSchedule()
    assert [exp.beta(i) for i in range(4)] == [1.0, 0.5, 0.25, 0.125]
    lin = BetaSchedule(kind="linear", beta0=0.9, decay=0.3, floor=0.1)
    assert [round(lin.beta(i), 6) for i in range(5)] == [0.9, 0.6, 0.3, 0.1, 0.1]
    assert BetaSchedule(kind="constant", beta0=0.3).beta(10) == 0.3
    with pytest.raises(ValueError):
        exp.beta(-1)
    assert expected_teacher_fraction(exp, 2) == pytest.approx(0.75)
    assert np.isnan(expected_teacher_fraction(exp, 0))


def test_compare_actions():
    space = ActionSpace()
    s = [FORWARD, PolicyAction(), FORWARD, None]
    t = [FORWARD, FORWARD, None, PolicyAction()]
    st = compare_actions(s, t, space)
    assert st.steps == 4 and st.compared == 2 and st.abstained == 1
    assert st.exact_buttons == 0.5 and st.camera_bin_accuracy == 0.75
    assert st.button_accuracy == pytest.approx(1 - 1 / 42)
    assert st.camera_mae_deg > 0
    empty = compare_actions([None], [None])
    assert empty.compared == 0 and empty.exact_buttons is None
    with pytest.raises(ValueError):
        compare_actions([FORWARD], [])


def test_privileged_teacher_needs_an_explicit_choice():
    full = ApproachTeacher(los_restricted=False)
    with pytest.raises(ContractViolation):
        DaggerCollector(full, IdleStudent())
    with pytest.raises(ContractViolation):
        DaggerRelabeler(full)
    with pytest.raises(ContractViolation):  # an arbitrary callable proves nothing about line of sight
        DaggerCollector(full, IdleStudent(), state_filter=lambda s: s)  # type: ignore[arg-type]
    with pytest.raises(ContractViolation):
        DaggerRelabeler(full, state_filter=lambda s: los_filter(s, CameraModel(W, H, 70.0)))  # type: ignore[arg-type]
    cam = CameraModel(W, H, 70.0)
    assert DaggerCollector(full, IdleStudent(), state_filter=LosFilter(cam, occlusion=VoxelOcclusion([]))).los_restricted
    assert not DaggerCollector(full, IdleStudent(), allow_privileged_teacher=True).los_restricted
    DaggerRelabeler(full, allow_privileged_teacher=True)


def test_los_filter_reports_only_occlusion_checked_states():
    cam = CameraModel(W, H, 70.0)
    st = TeacherState.from_practice_snapshot(_snapshot(1))
    assert not los_filter(st, cam).los_filtered  # frustum culling alone is not line of sight
    assert los_filter(st, cam, occlusion=VoxelOcclusion([])).los_filtered
    wall = VoxelOcclusion([(x, y, 4) for x in range(-3, 4) for y in range(60, 70)])
    hidden = LosFilter(cam, occlusion=wall)(st)
    assert hidden.los_filtered and hidden.entities == ()
    assert not LosFilter(cam)(st).los_filtered  # no occlusion data: unverified
    solids = st.model_copy(update={"blocks": ()})
    assert not LosFilter(cam, blocks_are_solids=True)(solids).los_filtered


async def test_online_rollout_records_student_states_with_teacher_targets(tmp_path):
    mode = TrainingMode(training_ruleset())
    h = build_test_harness()
    stepper = mode.sync_stepper(lambda tok: ManualSyncStepper(tok, snapshot=_snapshot))
    teacher, student = ApproachTeacher(), IdleStudent()
    collector = DaggerCollector(teacher, student, BetaSchedule(), rng=random.Random(3))
    manifest = make_manifest("dagger-0", source=EpisodeSource.DAGGER, dagger_iteration=1, width=W, height=H, scenario_id="fortress.blaze_bunker")
    with EpisodeWriter(tmp_path, manifest) as w:
        async with mode.env(h.body, stepper, frames=CountingFrameSource(W, H)) as env:
            stats = await collector.rollout(env, w, iteration=1, max_steps=40)
    assert stats.steps == 40 and stats.ticks == 40 and stats.beta == 0.5
    assert stats.teacher_executed + stats.student_executed == 40 and stats.apply_failed == 0
    assert 10 < stats.teacher_executed < 30  # beta 0.5 over 40 steps, all with a teacher state
    assert stats.agreement.abstained == 0  # reset takes a snapshot too, so step 0 has a target
    r = EpisodeReader(tmp_path / "dagger-0")
    assert r.validate() == []
    steps = r.steps()
    assert steps[0].tick == 0  # the reset snapshot's tick
    assert all(s.target == ActionSpace().round_trip(FORWARD) and s.target_by is ActionSource.TEACHER for s in steps)
    assert {s.executed_by for s in steps} == {ActionSource.TEACHER, ActionSource.STUDENT}
    assert set(r.teacher_states()) == set(range(40))
    assert all(st.provenance is Provenance.PRIVILEGED for st in r.teacher_states().values())
    # the student only ever received frames, observations and its own executed history
    frame, obs, hist = student.inputs[5]
    assert frame is not None and frame.pixels.shape == (H, W, 3) and obs is not None
    assert all(isinstance(a, PolicyAction) for a in hist) and len(hist) == 5
    with pytest.raises(ContractViolation):
        async with mode.env(h.body, stepper) as env:
            with EpisodeWriter(tmp_path, make_manifest("wrong-iter", source=EpisodeSource.DAGGER, dagger_iteration=0, width=W, height=H)) as w2:
                await collector.rollout(env, w2, iteration=1, max_steps=1)


async def test_rollout_with_los_filter_and_done(tmp_path):
    mode = TrainingMode(training_ruleset())
    h = build_test_harness()
    stepper = mode.sync_stepper(lambda tok: ManualSyncStepper(tok, snapshot=_snapshot))
    teacher = ApproachTeacher(los_restricted=False)
    cam = CameraModel(W, H, 70.0)
    collector = DaggerCollector(teacher, IdleStudent(), BetaSchedule(kind="constant", beta0=1.0), state_filter=LosFilter(cam, occlusion=VoxelOcclusion([])))
    with EpisodeWriter(tmp_path, make_manifest("dagger-los", source=EpisodeSource.DAGGER, dagger_iteration=0, width=W, height=H)) as w:
        async with mode.env(h.body, stepper, frames=CountingFrameSource(W, H)) as env:
            stats = await collector.rollout(env, w, iteration=0, max_steps=50, done=lambda t: t.step is not None and t.step.server_tick >= 5)
    assert stats.steps == 5 and stats.teacher_executed == 5 and stats.los_unverified == 0
    assert teacher.seen and all(s.los_filtered for s in teacher.seen)


async def test_unverifiable_los_states_make_the_teacher_abstain(tmp_path):
    mode = TrainingMode(training_ruleset())
    h = build_test_harness()
    stepper = mode.sync_stepper(lambda tok: ManualSyncStepper(tok, snapshot=_snapshot))
    teacher = ApproachTeacher(los_restricted=False)
    collector = DaggerCollector(teacher, IdleStudent(), BetaSchedule(kind="constant", beta0=1.0), state_filter=LosFilter(CameraModel(W, H, 70.0)))
    with EpisodeWriter(tmp_path, make_manifest("dagger-unverified", source=EpisodeSource.DAGGER, dagger_iteration=0, width=W, height=H)) as w:
        async with mode.env(h.body, stepper) as env:
            stats = await collector.rollout(env, w, iteration=0, max_steps=3)
    assert stats.los_unverified == 3 and stats.teacher_executed == 0 and teacher.seen == []
    assert all(s.target is None for s in EpisodeReader(tmp_path / "dagger-unverified").steps())
    # a full-state teacher allowed explicitly must be recorded as such
    full = DaggerCollector(teacher, IdleStudent(), allow_privileged_teacher=True)
    with pytest.raises(ContractViolation):
        async with mode.env(h.body, stepper) as env:
            with EpisodeWriter(tmp_path, make_manifest("claims-los", source=EpisodeSource.DAGGER, dagger_iteration=0, width=W, height=H)) as w2:
                await full.rollout(env, w2, iteration=0, max_steps=1)


async def test_refused_body_primitives_are_not_recorded_as_executed(tmp_path):
    mode = TrainingMode(training_ruleset())
    h = build_test_harness()
    h.actuator.fail_on.add("look")
    stepper = mode.sync_stepper(lambda tok: ManualSyncStepper(tok, snapshot=_snapshot))
    collector = DaggerCollector(ApproachTeacher(), IdleStudent(), BetaSchedule(kind="constant", beta0=1.0))
    with EpisodeWriter(tmp_path, make_manifest("dagger-fail", source=EpisodeSource.DAGGER, dagger_iteration=0, width=W, height=H)) as w:
        async with mode.env(h.body, stepper) as env:
            stats = await collector.rollout(env, w, iteration=0, max_steps=4)
    assert stats.apply_failed == 4 and stats.teacher_executed == 0
    steps = EpisodeReader(tmp_path / "dagger-fail").steps()
    assert all(s.executed is None and s.executed_by is ActionSource.NONE for s in steps)
    assert all(s.target is not None for s in steps)  # the teacher's label for the state is still valid


def test_offline_relabel_from_stored_teacher_states(tmp_path):
    src = make_manifest("rollout-7", source=EpisodeSource.STUDENT_ROLLOUT, width=W, height=H, scenario_id="end.dragon_perch")
    with EpisodeWriter(tmp_path / "raw", src) as w:
        for i in range(6):
            state = TeacherState(
                provenance=Provenance.STATE_LOS,
                tick=i,
                entities=(TeacherEntity(ref="d", type_id="minecraft:ender_dragon"),) if i % 2 == 0 else (),
            )
            lab = [DetectorLabel(frame_id=i, cls="hitbox.dragon.head", bbox_px=(1, 1, 9, 9), image_size=(W, H), provenance=Provenance.STATE_LOS)]
            w.add_step(
                pixels=np.full((H, W, 3), i, np.uint8), tick=i, executed=PolicyAction(), executed_by=ActionSource.STUDENT,
                teacher=state if i != 5 else None, labels=lab, vfov_deg=80.0 if i == 3 else None,
            )
    reader = EpisodeReader(tmp_path / "raw" / "rollout-7")
    manifest, stats = DaggerRelabeler(ApproachTeacher()).relabel(reader, str(tmp_path / "dagger"), iteration=2)
    assert manifest.source is EpisodeSource.DAGGER and manifest.parent_episode == "rollout-7" and manifest.dagger_iteration == 2
    assert manifest.scenario_id == "end.dragon_perch" and manifest.complete
    out = EpisodeReader(tmp_path / "dagger" / "rollout-7.dagger2")
    assert out.validate() == []
    targets = [s.target is not None for s in out.steps()]
    assert targets == [True, False, True, False, True, False]
    assert stats.compared == 3 and stats.abstained == 3 and stats.exact_buttons == 0.0
    assert sorted(out.labels()) == list(range(6)) and np.array_equal(out.frame(3), reader.frame(3))
    assert out.labelled_frames() == frozenset(range(6)) and out.camera_for(3).vfov_deg == 80.0
    with pytest.raises(ContractViolation):
        ruleset_rec = make_manifest("rr", run_mode=RunMode.RULESET_PAUSE, source=EpisodeSource.STUDENT_ROLLOUT, width=W, height=H)
        with EpisodeWriter(tmp_path / "rr", ruleset_rec) as w:
            w.add_step(pixels=np.zeros((H, W, 3), np.uint8))
        DaggerRelabeler(ApproachTeacher()).relabel(EpisodeReader(tmp_path / "rr" / "rr"), str(tmp_path / "x"), iteration=0)


def test_aggregate_iterations(tmp_path):
    for i in range(3):
        with EpisodeWriter(tmp_path, make_manifest(f"d{i}", source=EpisodeSource.DAGGER, dagger_iteration=i, width=W, height=H)) as w:
            w.add_step(pixels=np.zeros((H, W, 3), np.uint8))
    with EpisodeWriter(tmp_path, make_manifest("teacher-only", width=W, height=H)) as w:
        w.add_step(pixels=np.zeros((H, W, 3), np.uint8))
    idx = EpisodeIndex([tmp_path])
    assert [r.episode_id for r in aggregate_iterations(idx.readers, up_to=1)] == ["d0", "d1"]
    assert [r.episode_id for r in aggregate_iterations(idx.readers)] == ["d0", "d1", "d2"]
