"""Episode dataset schema (``rsg-training/episode@1``), writer, reader and index.

An episode is one recorded stretch of play: frames, the action executed after each frame,
the training target action, cursor paths, and (separately stored) privileged teacher state
and detector labels. On disk::

    <root>/<episode_id>/
        manifest.json     EpisodeManifest (written last; ``complete`` marks a closed episode)
        steps.jsonl       one EpisodeStep per line (student-visible: frame refs and actions)
        teacher.jsonl     {"index": i, "state": TeacherState}  PRIVILEGED / STATE_LOS / SIM only
        labels.jsonl      DetectorLabel per line (teacher-projected or practice-mod labels)
        frames/00000000.png ...

Step semantics: step ``i`` holds the frame observed at ``tick`` and the action that was
executed for the following tick(s) until step ``i + 1`` (one tick per step at 20 Hz). The
``executed`` action is what actually happened in the game; ``target`` is the supervised
label (equal to ``executed`` for teacher and human episodes; the teacher's relabel in
DAgger episodes; an IDM prediction with confidence in IDM-labelled episodes).

The privileged boundary is kept in the data:

* teacher records and labels live in their own files, so a student loader
  (:meth:`EpisodeReader.student_samples`) never opens them;
* teacher records must carry a teacher provenance (schema-enforced);
* an episode recorded in a ruleset run (``run_mode.is_ruleset``) may hold only student
  rollouts: the writer refuses teacher state and labels for it.

Label completeness: a step's ``labelled`` flag says its frame's labels are complete ground
truth (possibly zero boxes). A frame without the flag is UNLABELLED (pose unknown, frame
skipped, no aligned label frame, visibility unknown), never "no objects", so detector
export uses only labelled frames as negatives.

Frame geometry: ``manifest.camera`` is the episode default; a frame recorded at another
FOV or GUI scale (runner practice switches to FOV 30 for eye alignment) records its own
``vfov_deg`` / ``gui_scale`` on its :class:`FrameRef`, and :meth:`EpisodeReader.camera_for`
gives the camera of that frame. ``manifest.client_settings_key`` records the
``ClientSettingsProfile.calibration_key()`` the frames were captured under, so data whose
settings differ from ruleset frames can be filtered out (:meth:`EpisodeIndex.filter`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Iterable, Iterator, Literal, Sequence

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.errors import ContractViolation
from rsg.core.ruleset import RunMode
from rsg.core.version import GAME_VERSION
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.labels import DetectorLabel

from .actions import PolicyAction
from .teacher import TeacherState

EPISODE_SCHEMA = "rsg-training/episode@1"
MANIFEST_FILE = "manifest.json"
STEPS_FILE = "steps.jsonl"
TEACHER_FILE = "teacher.jsonl"
LABELS_FILE = "labels.jsonl"
FRAMES_DIR = "frames"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


class EpisodeSource(StrEnum):
    """Where an episode's actions came from."""

    TEACHER_LOS = "teacher_los"  # LOS-restricted StateBody teacher (default teacher)
    TEACHER_PRIVILEGED = "teacher_privileged"  # full-state teacher (scripted bot with full state)
    HUMAN_INPUT_LOGGED = "human_input_logged"  # human play with keyboard/mouse logging (IDM training data)
    IDM_LABELLED = "idm_labelled"  # video whose actions were inferred by the IDM
    STUDENT_ROLLOUT = "student_rollout"  # the learned policy acting (targets may be absent)
    DAGGER = "dagger"  # student rollout relabelled by the teacher
    PRACTICE_LABELS = "practice_labels"  # detector data from the practice mod's label stream
    SIM = "sim"  # SimBody episodes (offline tests and smoke training)


class ActionSource(StrEnum):
    TEACHER = "teacher"
    STUDENT = "student"
    HUMAN = "human"
    IDM = "idm"
    NONE = "none"


class SegmentTag(StrEnum):
    """Run segments used to weight data (the design weights bastion, fortress, eye and End play)."""

    OVERWORLD = "overworld"
    PORTAL = "portal"
    NETHER_TRAVEL = "nether_travel"
    BASTION = "bastion"
    FORTRESS = "fortress"
    EYE_MEASUREMENT = "eye_measurement"
    STRONGHOLD = "stronghold"
    END = "end"
    SURVIVAL = "survival"
    GUI = "gui"


class SegmentSpan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tag: SegmentTag
    start_step: int = Field(ge=0)
    end_step: int = Field(ge=0)  # exclusive

    @model_validator(mode="after")
    def _order(self) -> "SegmentSpan":
        if self.end_step <= self.start_step:
            raise ValueError("a segment spans at least one step (end_step > start_step)")
        return self

    def contains(self, index: int) -> bool:
        return self.start_step <= index < self.end_step


class CameraIntrinsics(BaseModel):
    """Recorded frame geometry: what the label projection and the student both assume."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    vfov_deg: float = Field(gt=0.0, lt=179.0)
    gui_scale: int | None = Field(default=None, ge=1)

    def camera_model(self) -> CameraModel:
        return CameraModel(self.width, self.height, self.vfov_deg)


class TeacherInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    los_restricted: bool
    version: str = "0"


class EpisodeManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_id: Literal["rsg-training/episode@1"] = Field(default=EPISODE_SCHEMA, alias="schema")
    episode_id: str
    source: EpisodeSource
    run_mode: RunMode
    ruleset_hash: str
    game_version: str = GAME_VERSION
    body_kind: str
    camera: CameraIntrinsics
    scenario_id: str | None = None
    teacher: TeacherInfo | None = None
    segments: tuple[SegmentSpan, ...] = ()
    dagger_iteration: int | None = Field(default=None, ge=0)
    parent_episode: str | None = None
    client_settings_key: str | None = None  # ClientSettingsProfile.calibration_key() of the capture settings
    created_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    frame_format: Literal["png"] = "png"
    n_steps: int = Field(default=0, ge=0)
    complete: bool = False
    notes: str = ""

    @field_validator("episode_id")
    @classmethod
    def _eid(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"episode_id {v!r} must be a lower-case slug ([a-z0-9._-], at most 128 chars)")
        return v

    @field_validator("game_version")
    @classmethod
    def _gv(cls, v: str) -> str:
        if v != GAME_VERSION:
            raise ValueError(f"episodes are recorded on Minecraft {GAME_VERSION}, got {v!r}")
        return v

    @model_validator(mode="after")
    def _rules(self) -> "EpisodeManifest":
        if self.run_mode.is_ruleset and self.source is not EpisodeSource.STUDENT_ROLLOUT:
            raise ValueError("a ruleset-run recording can only be a student rollout (no teacher data exists there)")
        if self.source in (EpisodeSource.TEACHER_LOS, EpisodeSource.TEACHER_PRIVILEGED, EpisodeSource.DAGGER) and self.teacher is None:
            raise ValueError(f"source {self.source.value!r} needs teacher info")
        if self.source is EpisodeSource.TEACHER_LOS and self.teacher is not None and not self.teacher.los_restricted:
            raise ValueError("a teacher_los episode needs a line-of-sight-restricted teacher")
        if self.source is EpisodeSource.DAGGER and self.dagger_iteration is None:
            raise ValueError("a DAgger episode records its iteration")
        return self

    @property
    def privileged_allowed(self) -> bool:
        """Teacher state and labels may be stored (never for ruleset-run recordings)."""
        return not self.run_mode.is_ruleset

    def segment_tags(self, index: int) -> frozenset[SegmentTag]:
        return frozenset(s.tag for s in self.segments if s.contains(index))


class CursorSample(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dt_ms: float = Field(ge=0.0)  # since the step's frame
    x: float
    y: float


class FrameRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    frame_id: int = Field(ge=0)
    file: str  # relative to the episode directory
    sha256: str
    wall_s: float | None = None  # capture clock (Frame.wall)
    vfov_deg: float | None = Field(default=None, gt=0.0, lt=179.0)  # this frame's rendered FOV when it differs from the manifest
    gui_scale: int | None = Field(default=None, ge=1)  # this frame's GUI scale when it differs from the manifest


class EpisodeStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=0)
    tick: int | None = None
    frame: FrameRef | None = None
    executed: PolicyAction | None = None
    executed_by: ActionSource = ActionSource.NONE
    target: PolicyAction | None = None
    target_by: ActionSource = ActionSource.NONE
    target_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    cursor_path: tuple[CursorSample, ...] = ()
    labelled: bool = False  # the frame's detector labels are complete (possibly zero boxes)

    @model_validator(mode="after")
    def _sources(self) -> "EpisodeStep":
        if self.labelled and self.frame is None:
            raise ValueError("only a step with a frame can be labelled")
        if (self.executed is None) != (self.executed_by is ActionSource.NONE):
            raise ValueError("executed and executed_by must be given together")
        if (self.target is None) != (self.target_by is ActionSource.NONE):
            raise ValueError("target and target_by must be given together")
        if self.target_confidence is not None and self.target is None:
            raise ValueError("target_confidence without a target")
        return self


class StudentSample(BaseModel):
    """What a student loader sees: a frame, its recent executed actions and the target. No teacher data."""

    model_config = ConfigDict(frozen=True)

    episode_id: str
    index: int
    frame: FrameRef | None
    history: tuple[PolicyAction, ...]  # executed actions of the previous steps, oldest first
    target: PolicyAction | None
    target_by: ActionSource
    target_confidence: float | None
    segments: frozenset[SegmentTag]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_jsonl_line(fh, obj: dict) -> None:  # type: ignore[no-untyped-def]
    fh.write(json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")


# --- writer ---------------------------------------------------------------------------------------------


class EpisodeWriter:
    """Writes one episode. Use as a context manager; the manifest is written on close."""

    def __init__(self, root: Path | str, manifest: EpisodeManifest, *, overwrite: bool = False) -> None:
        if manifest.complete or manifest.n_steps:
            raise ContractViolation("start an episode from a fresh manifest (n_steps=0, complete=False)")
        self.root = Path(root) / manifest.episode_id
        if self.root.exists() and any(self.root.iterdir()) and not overwrite:
            raise FileExistsError(f"episode directory {self.root} already exists")
        (self.root / FRAMES_DIR).mkdir(parents=True, exist_ok=True)
        self._manifest = manifest
        self._steps = (self.root / STEPS_FILE).open("w", encoding="utf-8")
        self._teacher = (self.root / TEACHER_FILE).open("w", encoding="utf-8") if manifest.privileged_allowed else None
        self._labels = (self.root / LABELS_FILE).open("w", encoding="utf-8") if manifest.privileged_allowed else None
        self._n = 0
        self._last_tick: int | None = None
        self._frame_ids: set[int] = set()
        self._segments: list[SegmentSpan] = list(manifest.segments)
        self._open_segments: dict[SegmentTag, int] = {}
        self._closed = False

    @property
    def manifest(self) -> EpisodeManifest:
        return self._manifest

    @property
    def n_steps(self) -> int:
        return self._n

    def __enter__(self) -> "EpisodeWriter":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close(complete=exc_type is None)

    def add_step(
        self,
        *,
        pixels: np.ndarray | None = None,
        tick: int | None = None,
        wall_s: float | None = None,
        executed: PolicyAction | None = None,
        executed_by: ActionSource = ActionSource.NONE,
        target: PolicyAction | None = None,
        target_by: ActionSource = ActionSource.NONE,
        target_confidence: float | None = None,
        cursor_path: Sequence[CursorSample] = (),
        teacher: TeacherState | None = None,
        labels: Sequence[DetectorLabel] = (),
        labelled: bool | None = None,
        frame_id: int | None = None,
        vfov_deg: float | None = None,
        gui_scale: int | None = None,
    ) -> EpisodeStep:
        """Append one step (frame, actions, and optionally teacher state and labels).

        ``labelled`` marks the frame's labels as complete ground truth; it defaults to True
        when ``labels`` is non-empty and False otherwise, so a frame with zero boxes is a
        detector negative only when the caller says so explicitly (``labelled=True``).
        ``vfov_deg`` / ``gui_scale`` record this frame's own geometry when it differs from
        the manifest's camera; labels must have been projected with the same FOV.
        """
        if self._closed:
            raise ContractViolation("episode already closed")
        if labelled is None:
            labelled = bool(labels)
        if labels and not labelled:
            raise ValueError("labels were given for a frame marked not labelled")
        if (teacher is not None or labels or labelled) and not self._manifest.privileged_allowed:
            raise ContractViolation("teacher state and labels cannot be stored with a ruleset-run recording")
        if tick is not None and self._last_tick is not None and tick < self._last_tick:
            raise ValueError(f"ticks must not decrease ({tick} after {self._last_tick})")
        index = self._n
        fid: int | None = None
        arr: np.ndarray | None = None
        if pixels is not None:
            cam = self._manifest.camera
            arr = np.asarray(pixels)
            if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 3 or arr.shape[:2] != (cam.height, cam.width):
                raise ValueError(f"frame must be uint8 {cam.height}x{cam.width}x3 (BGR), got {arr.dtype} {arr.shape}")
            fid = index if frame_id is None else frame_id
            if fid in self._frame_ids:
                raise ValueError(f"duplicate frame id {fid}")
        elif labels or labelled:
            raise ValueError("labels need a frame")
        frame_vfov = vfov_deg if vfov_deg is not None else self._manifest.camera.vfov_deg
        for lab in labels:
            if lab.frame_id != fid:
                raise ValueError(f"label frame_id {lab.frame_id} != step frame id {fid}")
            if tuple(lab.image_size) != (self._manifest.camera.width, self._manifest.camera.height):
                raise ValueError(f"label image size {lab.image_size} != recorded frame size")
            if lab.vfov_deg is not None and abs(lab.vfov_deg - frame_vfov) > 0.5:
                raise ValueError(f"label projected at FOV {lab.vfov_deg} on a frame recorded at FOV {frame_vfov}")
        # every check passed: now write (nothing is written for a refused step)
        frame_ref: FrameRef | None = None
        if arr is not None and fid is not None:
            rel = f"{FRAMES_DIR}/{fid:08d}.png"
            path = self.root / rel
            if not cv2.imwrite(str(path), arr):
                raise OSError(f"could not write {path}")
            frame_ref = FrameRef(
                frame_id=fid, file=rel, sha256=_sha256(path), wall_s=wall_s,
                vfov_deg=vfov_deg if vfov_deg is not None and vfov_deg != self._manifest.camera.vfov_deg else None,
                gui_scale=gui_scale if gui_scale is not None and gui_scale != self._manifest.camera.gui_scale else None,
            )
            self._frame_ids.add(fid)
        step = EpisodeStep(
            index=index,
            tick=tick,
            frame=frame_ref,
            executed=executed,
            executed_by=executed_by,
            target=target,
            target_by=target_by,
            target_confidence=target_confidence,
            cursor_path=tuple(cursor_path),
            labelled=labelled,
        )
        _write_jsonl_line(self._steps, step.model_dump(mode="json"))
        if teacher is not None and self._teacher is not None:
            _write_jsonl_line(self._teacher, {"index": index, "state": teacher.model_dump(mode="json")})
        if self._labels is not None:
            for lab in labels:
                _write_jsonl_line(self._labels, lab.model_dump(mode="json"))
        self._n += 1
        if tick is not None:
            self._last_tick = tick
        return step

    def begin_segment(self, tag: SegmentTag) -> None:
        if tag in self._open_segments:
            raise ContractViolation(f"segment {tag.value} already open")
        self._open_segments[tag] = self._n

    def end_segment(self, tag: SegmentTag) -> None:
        start = self._open_segments.pop(tag, None)
        if start is None:
            raise ContractViolation(f"segment {tag.value} is not open")
        if self._n > start:
            self._segments.append(SegmentSpan(tag=tag, start_step=start, end_step=self._n))

    def close(self, *, complete: bool = True) -> EpisodeManifest:
        """Close files and write the manifest. ``complete=False`` marks an aborted episode."""
        if self._closed:
            return self._manifest
        for tag in list(self._open_segments):
            self.end_segment(tag)
        for fh in (self._steps, self._teacher, self._labels):
            if fh is not None:
                fh.close()
        self._manifest = self._manifest.model_copy(
            update={"n_steps": self._n, "complete": complete, "segments": tuple(self._segments)}
        )
        EpisodeManifest.model_validate(self._manifest.model_dump(mode="json", by_alias=True))  # full re-validation
        (self.root / MANIFEST_FILE).write_text(
            json.dumps(self._manifest.model_dump(mode="json", by_alias=True), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        self._closed = True
        return self._manifest


# --- reader ---------------------------------------------------------------------------------------------


def _read_jsonl(path: Path) -> Iterator[tuple[int, dict]]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fh:
        for i, line in enumerate(fh, start=1):
            line = line.strip()
            if line:
                yield i, json.loads(line)


class EpisodeReader:
    """Reads one episode directory. Teacher data is loaded only on explicit request."""

    def __init__(self, path: Path | str, *, allow_incomplete: bool = False) -> None:
        self.path = Path(path)
        mpath = self.path / MANIFEST_FILE
        if not mpath.exists():
            raise FileNotFoundError(f"{self.path} has no {MANIFEST_FILE} (episode never closed?)")
        self.manifest = EpisodeManifest.model_validate(json.loads(mpath.read_text(encoding="utf-8")))
        if not self.manifest.complete and not allow_incomplete:
            raise ValueError(f"episode {self.manifest.episode_id} is incomplete (aborted recording)")
        self._steps: list[EpisodeStep] | None = None

    @property
    def episode_id(self) -> str:
        return self.manifest.episode_id

    def steps(self) -> list[EpisodeStep]:
        if self._steps is None:
            self._steps = [EpisodeStep.model_validate(d) for _, d in _read_jsonl(self.path / STEPS_FILE)]
        return self._steps

    def __len__(self) -> int:
        return len(self.steps())

    def frame(self, step: EpisodeStep | int, *, verify: bool = False) -> np.ndarray:
        st = self.steps()[step] if isinstance(step, int) else step
        if st.frame is None:
            raise KeyError(f"step {st.index} has no frame")
        path = self.path / st.frame.file
        if verify and _sha256(path) != st.frame.sha256:
            raise ValueError(f"frame {path} does not match its recorded hash")
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise OSError(f"could not read {path}")
        return img

    def teacher_states(self) -> dict[int, TeacherState]:
        """Privileged teacher records by step index (teacher / scorer / label projection only)."""
        return {int(d["index"]): TeacherState.model_validate(d["state"]) for _, d in _read_jsonl(self.path / TEACHER_FILE)}

    def camera_for(self, step: EpisodeStep | int) -> CameraModel:
        """The camera of one step's frame (its own FOV when recorded, else the manifest's)."""
        st = self.steps()[step] if isinstance(step, int) else step
        cam = self.manifest.camera
        vfov = st.frame.vfov_deg if st.frame is not None and st.frame.vfov_deg is not None else cam.vfov_deg
        return CameraModel(cam.width, cam.height, vfov)

    def labelled_frames(self) -> frozenset[int]:
        """Frame ids whose labels are complete ground truth (possibly zero boxes)."""
        return frozenset(st.frame.frame_id for st in self.steps() if st.labelled and st.frame is not None)

    def labels(self) -> dict[int, list[DetectorLabel]]:
        out: dict[int, list[DetectorLabel]] = {}
        for _, d in _read_jsonl(self.path / LABELS_FILE):
            lab = DetectorLabel.model_validate(d)
            out.setdefault(lab.frame_id, []).append(lab)
        return out

    def student_samples(self, history: int = 0) -> Iterator[StudentSample]:
        """Student-visible samples: frame, the last ``history`` executed actions, the target."""
        steps = self.steps()
        for st in steps:
            past = [s.executed for s in steps[max(0, st.index - history) : st.index] if s.executed is not None] if history else []
            yield StudentSample(
                episode_id=self.episode_id,
                index=st.index,
                frame=st.frame,
                history=tuple(past),
                target=st.target,
                target_by=st.target_by,
                target_confidence=st.target_confidence,
                segments=self.manifest.segment_tags(st.index),
            )

    def validate(self, *, verify_hashes: bool = True) -> list[str]:
        """Every structural problem with the episode (empty list = valid)."""
        problems: list[str] = []
        m = self.manifest
        try:
            steps = self.steps()
        except (ValueError, json.JSONDecodeError) as exc:
            return [f"steps unreadable: {exc}"]
        if len(steps) != m.n_steps:
            problems.append(f"manifest n_steps {m.n_steps} != {len(steps)} steps")
        last_tick: int | None = None
        frame_ids: set[int] = set()
        for i, st in enumerate(steps):
            if st.index != i:
                problems.append(f"step {i} has index {st.index}")
            if st.tick is not None:
                if last_tick is not None and st.tick < last_tick:
                    problems.append(f"step {i}: tick {st.tick} decreases")
                last_tick = st.tick
            if st.frame is not None:
                if st.frame.frame_id in frame_ids:
                    problems.append(f"step {i}: duplicate frame id {st.frame.frame_id}")
                frame_ids.add(st.frame.frame_id)
                p = self.path / st.frame.file
                if not p.exists():
                    problems.append(f"step {i}: missing frame file {st.frame.file}")
                elif verify_hashes and _sha256(p) != st.frame.sha256:
                    problems.append(f"step {i}: frame hash mismatch")
        for s in m.segments:
            if s.end_step > len(steps):
                problems.append(f"segment {s.tag.value} ends at {s.end_step} past {len(steps)} steps")
        has_teacher = (self.path / TEACHER_FILE).exists() and (self.path / TEACHER_FILE).stat().st_size > 0
        if not m.privileged_allowed and any(st.labelled for st in steps):
            problems.append("ruleset-run recording marks frames as labelled")
        has_labels = (self.path / LABELS_FILE).exists() and (self.path / LABELS_FILE).stat().st_size > 0
        if not m.privileged_allowed and (has_teacher or has_labels):
            problems.append("ruleset-run recording contains teacher data or labels")
        try:
            for idx in self.teacher_states():
                if not 0 <= idx < len(steps):
                    problems.append(f"teacher record for missing step {idx}")
        except ValueError as exc:
            problems.append(f"teacher records invalid: {exc}")
        try:
            labelled = self.labelled_frames()
            for fid, labs in self.labels().items():
                if fid not in frame_ids:
                    problems.append(f"labels for missing frame {fid}")
                elif fid not in labelled:
                    problems.append(f"labels on frame {fid}, which is not marked labelled")
                for lab in labs:
                    if tuple(lab.image_size) != (m.camera.width, m.camera.height):
                        problems.append(f"label on frame {fid} has image size {lab.image_size}")
        except ValueError as exc:
            problems.append(f"labels invalid: {exc}")
        return problems


# --- dataset index and weighting -----------------------------------------------------------------------------


class SegmentWeights(BaseModel):
    """Per-segment sampling weights. A step takes the largest weight of its segments.

    The defaults up-weight the segments with no public action-labelled data (bastion,
    fortress, eye measurement, End), as the training plan prescribes. They are training
    hyper-parameters, not game numbers.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    weights: dict[SegmentTag, float] = Field(
        default_factory=lambda: {
            SegmentTag.BASTION: 3.0,
            SegmentTag.FORTRESS: 3.0,
            SegmentTag.EYE_MEASUREMENT: 3.0,
            SegmentTag.END: 3.0,
        }
    )
    default: float = Field(default=1.0, ge=0.0)

    @field_validator("weights")
    @classmethod
    def _nonneg(cls, v: dict[SegmentTag, float]) -> dict[SegmentTag, float]:
        for k, w in v.items():
            if not (w >= 0 and math.isfinite(w)):
                raise ValueError(f"weight for {k} must be finite and >= 0")
        return v

    def weight(self, tags: Iterable[SegmentTag]) -> float:
        ws = [self.weights.get(t, self.default) for t in tags]
        return max(ws) if ws else self.default


class EpisodeIndex:
    """All complete episodes under one or more roots, with filters and weighted sampling."""

    def __init__(self, roots: Iterable[Path | str], *, include_incomplete: bool = False) -> None:
        self.readers: list[EpisodeReader] = []
        self.skipped: list[tuple[Path, str]] = []
        for root in roots:
            for mpath in sorted(Path(root).glob(f"*/{MANIFEST_FILE}")):
                try:
                    self.readers.append(EpisodeReader(mpath.parent, allow_incomplete=include_incomplete))
                except (ValueError, FileNotFoundError) as exc:
                    self.skipped.append((mpath.parent, str(exc)))

    def __len__(self) -> int:
        return len(self.readers)

    def filter(
        self,
        *,
        sources: Iterable[EpisodeSource] | None = None,
        segments: Iterable[SegmentTag] | None = None,
        scenario_ids: Iterable[str] | None = None,
        client_settings_keys: Iterable[str] | None = None,
    ) -> list[EpisodeReader]:
        """Episodes matching every given filter. ``client_settings_keys`` keeps only episodes
        captured under one of those calibration keys (episodes without a key are dropped)."""
        keys = set(client_settings_keys) if client_settings_keys is not None else None
        src = set(sources) if sources is not None else None
        seg = set(segments) if segments is not None else None
        scn = set(scenario_ids) if scenario_ids is not None else None
        out: list[EpisodeReader] = []
        for r in self.readers:
            m = r.manifest
            if src is not None and m.source not in src:
                continue
            if scn is not None and m.scenario_id not in scn:
                continue
            if keys is not None and m.client_settings_key not in keys:
                continue
            if seg is not None and not ({s.tag for s in m.segments} & seg):
                continue
            out.append(r)
        return out


def step_weights(reader: EpisodeReader, weights: SegmentWeights, *, require_target: bool = True) -> np.ndarray:
    """Sampling weight per step (0 for steps without a target when ``require_target``)."""
    out = np.zeros(len(reader), dtype=np.float64)
    for st in reader.steps():
        if require_target and st.target is None:
            continue
        out[st.index] = weights.weight(reader.manifest.segment_tags(st.index))
    return out


def sample_steps(
    readers: Sequence[EpisodeReader],
    weights: SegmentWeights,
    n: int,
    rng: np.random.Generator,
    *,
    require_target: bool = True,
) -> list[tuple[str, int]]:
    """Draw ``n`` (episode_id, step index) pairs with probability proportional to the weights."""
    keys: list[tuple[str, int]] = []
    ws: list[np.ndarray] = []
    for r in readers:
        w = step_weights(r, weights, require_target=require_target)
        ws.append(w)
        keys.extend((r.episode_id, i) for i in range(len(w)))
    if not keys:
        return []
    allw = np.concatenate(ws)
    total = allw.sum()
    if total <= 0:
        return []
    picks = rng.choice(len(keys), size=n, replace=True, p=allw / total)
    return [keys[i] for i in picks]
