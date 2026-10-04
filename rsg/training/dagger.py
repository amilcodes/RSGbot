"""DAgger: the privileged teacher relabels the student's own states (Track B).

Learning-by-cheating style distillation: a teacher with state access (by default the
line-of-sight-restricted StateBody agent) acts well; a pixel student imitates it. Pure
behaviour cloning compounds errors once the student drifts into states the teacher never
visited, so DAgger rolls the STUDENT out (mixed with the teacher at rate ``beta_i``),
records the states it reaches, asks the teacher what it would have done there, and
aggregates those relabelled steps into the training set iteration after iteration.

* :class:`Teacher` / :class:`StudentPolicy` are the two interfaces.
* :class:`BetaSchedule` gives the probability of executing the teacher's action at iteration i.
* :class:`DaggerCollector` runs one rollout in a frozen-tick
  :class:`~rsg.training.training_mode.SteppedEnv` (TRAINING only) and writes a DAGGER
  episode: ``executed`` is what ran, ``target`` is the teacher's action for that state.
* :class:`DaggerRelabeler` relabels an already recorded student rollout offline from its
  stored teacher states (for example after improving the teacher).
* :func:`compare_actions` scores student/teacher agreement (for monitoring; teacher trackers
  score episodes and are never student inputs).

The teacher sees privileged state; to narrow the distribution shift the design requires an
LOS-restricted teacher or a verified :class:`~rsg.training.label_projection.LosFilter`
(occlusion-checked; an arbitrary callable is not accepted). A state the filter could not
occlusion-check (``los_filtered`` False) gets no teacher action: the teacher abstains there
rather than acting on unfiltered state. A full-state teacher is refused unless explicitly
allowed, and only then is a manifest written with ``los_restricted=False``.

Recording is honest about execution: a step's ``executed`` action is written only when the
body applied every primitive of it (``Transition.applied``); otherwise ``executed`` is
None and the step is counted in ``RolloutStats.apply_failed``.
"""

from __future__ import annotations

import math
import random
from typing import Callable, Literal, Protocol, Sequence, runtime_checkable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.errors import ContractViolation
from rsg.core.observation import Frame, Observation

from .actions import ActionChunk, ActionSpace, PolicyAction
from .episodes import ActionSource, EpisodeManifest, EpisodeReader, EpisodeSource, EpisodeWriter, TeacherInfo
from .label_projection import LosFilter
from .teacher import TeacherState
from .training_mode import SteppedEnv, Transition


@runtime_checkable
class Teacher(Protocol):
    """A policy over privileged state. ``None`` means the teacher abstains (unknown state)."""

    name: str
    los_restricted: bool

    def act(self, state: TeacherState) -> PolicyAction | None: ...


@runtime_checkable
class StudentPolicy(Protocol):
    """The pixel student. Sees only the frame, pixel readings and its own action history."""

    name: str

    def act(self, frame: Frame | None, observation: Observation | None, history: Sequence[PolicyAction]) -> PolicyAction: ...


class BetaSchedule(BaseModel):
    """P(execute the teacher's action) at DAgger iteration i (iteration 0 is usually pure teacher)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["exponential", "linear", "constant"] = "exponential"
    beta0: float = Field(default=1.0, ge=0.0, le=1.0)
    decay: float = Field(default=0.5, ge=0.0)
    floor: float = Field(default=0.0, ge=0.0, le=1.0)

    def beta(self, iteration: int) -> float:
        if iteration < 0:
            raise ValueError("iteration must be >= 0")
        if self.kind == "constant":
            b = self.beta0
        elif self.kind == "linear":
            b = self.beta0 - self.decay * iteration
        else:
            b = self.beta0 * (self.decay**iteration)
        return min(1.0, max(self.floor, b))


class AgreementStats(BaseModel):
    """How closely student actions match teacher actions on the same states."""

    model_config = ConfigDict(frozen=True)

    steps: int
    compared: int  # steps where both actions exist
    abstained: int  # teacher abstained
    exact_buttons: float | None  # fraction with the whole button vector equal
    button_accuracy: float | None  # mean per-button accuracy
    camera_mae_deg: float | None  # mean absolute camera difference over both axes (after quantisation)
    camera_bin_accuracy: float | None  # fraction of camera axes in the same bin


def compare_actions(
    student: Sequence[PolicyAction | None],
    teacher: Sequence[PolicyAction | None],
    space: ActionSpace | None = None,
) -> AgreementStats:
    if len(student) != len(teacher):
        raise ValueError("student and teacher sequences must align step by step")
    space = space or ActionSpace()
    pairs = [(s, t) for s, t in zip(student, teacher) if s is not None and t is not None]
    abstained = sum(1 for t in teacher if t is None)
    if not pairs:
        return AgreementStats(steps=len(student), compared=0, abstained=abstained, exact_buttons=None,
                              button_accuracy=None, camera_mae_deg=None, camera_bin_accuracy=None)
    sb, sc = space.encode_arrays([p[0] for p in pairs])
    tb, tc = space.encode_arrays([p[1] for p in pairs])
    sdeg = space.camera.decode(sc)
    tdeg = space.camera.decode(tc)
    return AgreementStats(
        steps=len(student),
        compared=len(pairs),
        abstained=abstained,
        exact_buttons=float(np.mean(np.all(sb == tb, axis=1))),
        button_accuracy=float(np.mean(sb == tb)),
        camera_mae_deg=float(np.mean(np.abs(sdeg - tdeg))),
        camera_bin_accuracy=float(np.mean(sc == tc)),
    )


def _check_teacher(teacher: Teacher, allow_privileged_teacher: bool, state_filter: LosFilter | None) -> None:
    if state_filter is not None and not isinstance(state_filter, LosFilter):
        raise ContractViolation("state_filter must be a label_projection.LosFilter (an arbitrary callable cannot prove line of sight)")
    if not teacher.los_restricted and state_filter is None and not allow_privileged_teacher:
        raise ContractViolation(
            f"teacher {teacher.name!r} is not line-of-sight restricted; pass a LosFilter "
            "(label_projection.LosFilter) or allow_privileged_teacher=True explicitly"
        )


def _filtered(state: TeacherState, state_filter: LosFilter | None) -> TeacherState | None:
    """The state the teacher may act on; None when an LOS filter could not verify it."""
    if state_filter is None:
        return state
    out = state_filter(state)
    return out if out.los_filtered else None


def teacher_is_los_restricted(teacher: Teacher, state_filter: LosFilter | None) -> bool:
    """What a manifest may claim: the teacher is LOS-restricted itself, or acts only on verified LOS states."""
    return bool(teacher.los_restricted) or isinstance(state_filter, LosFilter)


class RolloutStats(BaseModel):
    model_config = ConfigDict(frozen=True)

    episode_id: str
    iteration: int
    beta: float
    steps: int
    ticks: int
    teacher_executed: int
    student_executed: int
    apply_failed: int = 0  # steps whose chunk the body did not fully apply (executed recorded as None)
    los_unverified: int = 0  # states the LOS filter could not occlusion-check (teacher abstained)
    agreement: AgreementStats


class DaggerCollector:
    """Collects one DAgger rollout in a stepped environment and writes it as an episode."""

    def __init__(
        self,
        teacher: Teacher,
        student: StudentPolicy,
        schedule: BetaSchedule | None = None,
        *,
        rng: random.Random | None = None,
        space: ActionSpace | None = None,
        state_filter: LosFilter | None = None,
        allow_privileged_teacher: bool = False,
        history: int = 8,
    ) -> None:
        _check_teacher(teacher, allow_privileged_teacher, state_filter)
        self.teacher = teacher
        self.student = student
        self.schedule = schedule or BetaSchedule()
        self.rng = rng or random.Random(0)
        self.space = space or ActionSpace()
        self.state_filter = state_filter
        self.history = history

    @property
    def los_restricted(self) -> bool:
        return teacher_is_los_restricted(self.teacher, self.state_filter)

    def _teacher_action(self, state: TeacherState | None) -> tuple[PolicyAction | None, bool]:
        """(teacher action, LOS-unverified flag)."""
        if state is None:
            return None, False
        s = _filtered(state, self.state_filter)
        if s is None:
            return None, True
        a = self.teacher.act(s)
        return (None if a is None else self.space.round_trip(a)), False

    async def rollout(
        self,
        env: SteppedEnv,
        writer: EpisodeWriter,
        *,
        iteration: int,
        max_steps: int,
        done: Callable[[Transition], bool] | None = None,
    ) -> RolloutStats:
        """Run up to ``max_steps`` one-tick steps; the writer's manifest must be a DAGGER episode."""
        m = writer.manifest
        if m.source is not EpisodeSource.DAGGER or m.dagger_iteration != iteration:
            raise ContractViolation("write DAgger rollouts into a DAGGER episode of the same iteration")
        if m.teacher is None or m.teacher.los_restricted != self.los_restricted:
            raise ContractViolation(
                f"the manifest's teacher.los_restricted must be {self.los_restricted} for this teacher and filter"
            )
        beta = self.schedule.beta(iteration)
        t = await env.reset()
        executed_hist: list[PolicyAction] = []
        students: list[PolicyAction | None] = []
        teachers: list[PolicyAction | None] = []
        n_teacher = n_student = n_failed = n_unverified = 0
        ticks = 0
        for _ in range(max_steps):
            state = t.teacher
            s_act = self.student.act(t.frame, t.observation, tuple(executed_hist[-self.history :]))
            t_act, unverified = self._teacher_action(state)
            n_unverified += int(unverified)
            use_teacher = t_act is not None and self.rng.random() < beta
            act = t_act if use_teacher and t_act is not None else s_act
            nxt = await env.step(ActionChunk.of(act))
            ran = nxt.applied
            if ran:
                n_teacher += int(use_teacher)
                n_student += int(not use_teacher)
                executed_hist.append(act)
            else:
                n_failed += 1
            writer.add_step(
                pixels=t.frame.pixels if t.frame is not None else None,
                tick=t.step.server_tick if t.step is not None else (state.tick if state is not None else None),
                wall_s=t.frame.wall if t.frame is not None else None,
                executed=act if ran else None,
                executed_by=(ActionSource.TEACHER if use_teacher else ActionSource.STUDENT) if ran else ActionSource.NONE,
                target=t_act,
                target_by=ActionSource.TEACHER if t_act is not None else ActionSource.NONE,
                teacher=state,
            )
            students.append(s_act)
            teachers.append(t_act)
            ticks += nxt.ticks
            t = nxt
            if done is not None and done(t):
                break
        return RolloutStats(
            episode_id=m.episode_id,
            iteration=iteration,
            beta=beta,
            steps=len(students),
            ticks=ticks,
            teacher_executed=n_teacher,
            student_executed=n_student,
            apply_failed=n_failed,
            los_unverified=n_unverified,
            agreement=compare_actions(students, teachers, self.space),
        )


class DaggerRelabeler:
    """Offline relabelling of a recorded rollout from its stored teacher states."""

    def __init__(
        self,
        teacher: Teacher,
        *,
        space: ActionSpace | None = None,
        state_filter: LosFilter | None = None,
        allow_privileged_teacher: bool = False,
        quantize: bool = True,
    ) -> None:
        _check_teacher(teacher, allow_privileged_teacher, state_filter)
        self.teacher = teacher
        self.space = space or ActionSpace()
        self.state_filter = state_filter
        self.quantize = quantize

    def relabel(self, reader: EpisodeReader, out_root: str, *, iteration: int, episode_id: str | None = None) -> tuple[EpisodeManifest, AgreementStats]:
        """Write a DAGGER copy of ``reader`` whose targets are the teacher's actions."""
        src = reader.manifest
        if not src.privileged_allowed:
            raise ContractViolation("a ruleset-run recording has no teacher states to relabel from")
        states = reader.teacher_states()
        labels = reader.labels()
        manifest = EpisodeManifest(
            episode_id=episode_id or f"{src.episode_id}.dagger{iteration}",
            source=EpisodeSource.DAGGER,
            run_mode=src.run_mode,
            ruleset_hash=src.ruleset_hash,
            body_kind=src.body_kind,
            camera=src.camera,
            scenario_id=src.scenario_id,
            teacher=TeacherInfo(name=self.teacher.name, los_restricted=teacher_is_los_restricted(self.teacher, self.state_filter)),
            segments=src.segments,
            dagger_iteration=iteration,
            parent_episode=src.episode_id,
            client_settings_key=src.client_settings_key,
        )
        executed: list[PolicyAction | None] = []
        targets: list[PolicyAction | None] = []
        with EpisodeWriter(out_root, manifest) as w:
            for st in reader.steps():
                state = states.get(st.index)
                target: PolicyAction | None = None
                s = _filtered(state, self.state_filter) if state is not None else None
                if s is not None:
                    target = self.teacher.act(s)
                    if target is not None and self.quantize:
                        target = self.space.round_trip(target)
                frame_labels = labels.get(st.frame.frame_id, []) if st.frame is not None else []
                w.add_step(
                    pixels=reader.frame(st) if st.frame is not None else None,
                    tick=st.tick,
                    wall_s=st.frame.wall_s if st.frame is not None else None,
                    executed=st.executed,
                    executed_by=st.executed_by,
                    target=target,
                    target_by=ActionSource.TEACHER if target is not None else ActionSource.NONE,
                    cursor_path=st.cursor_path,
                    teacher=state,
                    labels=frame_labels,
                    labelled=st.labelled,
                    frame_id=st.frame.frame_id if st.frame is not None else None,
                    vfov_deg=st.frame.vfov_deg if st.frame is not None else None,
                    gui_scale=st.frame.gui_scale if st.frame is not None else None,
                )
                executed.append(st.executed)
                targets.append(target)
            out = w.close()
        return out, compare_actions(executed, targets, self.space)


def aggregate_iterations(readers: Sequence[EpisodeReader], up_to: int | None = None) -> list[EpisodeReader]:
    """DAgger's aggregated dataset: every DAGGER episode of iterations ``<= up_to`` (all if None)."""
    out = []
    for r in readers:
        m = r.manifest
        if m.source is not EpisodeSource.DAGGER or m.dagger_iteration is None:
            continue
        if up_to is None or m.dagger_iteration <= up_to:
            out.append(r)
    return sorted(out, key=lambda r: (r.manifest.dagger_iteration or 0, r.episode_id))


def expected_teacher_fraction(schedule: BetaSchedule, iterations: int) -> float:
    """Mean beta over the first ``iterations`` iterations (share of teacher-executed steps)."""
    if iterations <= 0:
        return math.nan
    return sum(schedule.beta(i) for i in range(iterations)) / iterations
