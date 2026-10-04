"""Test doubles for the training module (offline tests only; never used by a real trainer).

    training_ruleset()      TRAINING / TRAINER ruleset
    OracleError             exception carrying a protocol error ``code``
    FakeOracleSession       scripted OracleSession (handlers per op, queued pushes)
    FakeTickBackend         the mod's tick semantics as FakeOracleSession handlers
    ManualSyncStepper       in-process SyncStepper over a ManualTickSource
    CountingFrameSource     FrameSource producing synthetic frames
    make_manifest           EpisodeManifest with test defaults
    practice_label_message  a minimal ``rsg-practice/labels@1`` message
"""

from __future__ import annotations

import itertools
from collections import defaultdict, deque
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from rsg.core.observation import Frame
from rsg.core.ruleset import CapabilityToken, ProcessRole, Ruleset, RunMode
from rsg.core.testing import ManualTickSource

from .episodes import CameraIntrinsics, EpisodeManifest, EpisodeSource, TeacherInfo
from .practice_labels import LABELS_SCHEMA
from .stepping import StepResult, SteppedObservation, SteppingConflict, SyncStepperAdapter, TickStatus


def training_ruleset(run_id: str = "test-training") -> Ruleset:
    return Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, run_id=run_id)


class OracleError(Exception):
    """What a practice client raises for an error response (``code`` per PROTOCOL.md section 4)."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


Handler = Callable[[dict[str, Any]], Any] | Any


class FakeOracleSession:
    """Scripted :class:`~rsg.training.label_source.OracleSession`."""

    def __init__(self, handlers: Mapping[str, Handler] | None = None, pushes: Mapping[str, Sequence[dict[str, Any]]] | None = None) -> None:
        self.handlers: dict[str, Handler] = dict(handlers or {})
        self.queues: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
        for ch, items in (pushes or {}).items():
            self.queues[ch].extend(items)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.subscribed: set[str] = set()

    async def call(self, op: str, args: Mapping[str, Any] | None = None) -> Any:
        a = dict(args or {})
        self.calls.append((op, a))
        if op == "unsubscribe":
            for ch in a.get("channels") or list(self.subscribed):
                self.subscribed.discard(ch)
            return {"subscribed": sorted(self.subscribed)}
        if op not in self.handlers:
            raise OracleError("unknown_op", op)
        h = self.handlers[op]
        if isinstance(h, BaseException):
            raise h
        return h(a) if callable(h) else h

    async def subscribe(self, channels: Sequence[str]) -> None:
        self.calls.append(("subscribe", {"channels": list(channels)}))
        self.subscribed.update(channels)

    async def next_push(self, channel: str, timeout_s: float | None = None) -> dict[str, Any] | None:
        q = self.queues[channel]
        return q.popleft() if q else None

    def ops(self) -> list[str]:
        return [c[0] for c in self.calls]


class FakeTickBackend:
    """The mod's tick controller (PROTOCOL.md section 11) for a FakeOracleSession."""

    def __init__(
        self,
        snapshot: Callable[[int], dict[str, Any]] | None = None,
        *,
        gate: str | None = None,
        max_step: int = 64,
        degraded_ticks: int = 0,
        snapshot_error: str | None = None,
        client_frames: bool = True,
    ) -> None:
        self.frozen = False
        self.server_tick = 1000
        self.frame = 50_000  # the client's render counter
        self.snapshot = snapshot
        self.gate = gate
        self.max_step = max_step
        self.degraded_ticks = degraded_ticks  # reported on every step (client absent / stalled)
        self.snapshot_error = snapshot_error  # snapshot fails with this reason
        self.client_frames = client_frames  # False: a dedicated server, no presented frame

    def _status(self) -> dict[str, Any]:
        return {"frozen": self.frozen, "tps": 20.0, "stepping": False, "pending_steps": 0, "server_tick": self.server_tick, "client_tick": self.server_tick, "gate": self.gate}

    def _gate(self) -> None:
        if self.gate is not None:
            raise OracleError(self.gate, "tick gate refused")

    def _freeze(self, _: dict[str, Any]) -> dict[str, Any]:
        self._gate()
        self.frozen = True
        return self._status()

    def _unfreeze(self, _: dict[str, Any]) -> dict[str, Any]:
        self._gate()
        self.frozen = False
        return self._status()

    def _step(self, args: dict[str, Any]) -> dict[str, Any]:
        self._gate()
        if not self.frozen:
            raise OracleError("conflict", "not frozen")
        n = int(args.get("n", 1))
        if not 1 <= n <= self.max_step:
            raise OracleError("bad_request", "n")
        self.server_tick += n
        self.frame += 3 * n  # about three rendered frames per tick
        await_frame = bool(args.get("await_frame", False))
        return {
            "stepped": n,
            "requested": n,
            "lockstep": bool(args.get("lockstep", True)),
            "degraded_ticks": self.degraded_ticks,
            "frame": self.frame if (await_frame and self.client_frames) else None,
            "server_tick": self.server_tick,
            "world_time": self.server_tick,
            "client_tick": self.server_tick,
            "wall_ms_elapsed": 1,
        }

    def _snapshot(self, _: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.snapshot_error is not None:
            raise OracleError("internal", self.snapshot_error)
        return self.snapshot(self.server_tick) if self.snapshot is not None else {"server_tick": self.server_tick}

    def _step_observe(self, args: dict[str, Any]) -> dict[str, Any]:
        step = self._step(args)
        if self.snapshot_error is not None:
            return {"step": step, "snapshot": None, "snapshot_error": self.snapshot_error}
        return {"step": step, "snapshot": self._snapshot()}

    def install(self, session: FakeOracleSession) -> FakeOracleSession:
        session.handlers.update(
            {
                "tick.status": lambda a: self._status(),
                "tick.freeze": self._freeze,
                "tick.unfreeze": self._unfreeze,
                "tick.step": self._step,
                "tick.step_observe": self._step_observe,
                "state.snapshot": self._snapshot,
            }
        )
        return session


class ManualSyncStepper(SyncStepperAdapter):
    """In-process stepper: advances a ManualTickSource; snapshot from a callable."""

    def __init__(self, *tokens: CapabilityToken, ticks: ManualTickSource | None = None, snapshot: Callable[[int], dict[str, Any]] | None = None) -> None:
        super().__init__(*tokens)
        self.ticks = ticks or ManualTickSource()
        self.snapshot = snapshot
        self.frozen = False
        self.freeze_calls = 0
        self.unfreeze_calls = 0

    def _status(self) -> TickStatus:
        return TickStatus(frozen=self.frozen, tps=20.0, server_tick=self.ticks.tick, client_tick=self.ticks.tick)

    async def status(self) -> TickStatus:
        return self._status()

    async def freeze(self) -> TickStatus:
        self.frozen = True
        self.freeze_calls += 1
        return self._status()

    async def unfreeze(self) -> TickStatus:
        self.frozen = False
        self.unfreeze_calls += 1
        return self._status()

    async def step(self, n: int = 1) -> StepResult:
        self._check_n(n)
        if not self.frozen:
            raise SteppingConflict("step while not frozen")
        self.ticks.advance(n)
        return StepResult(stepped=n, server_tick=self.ticks.tick)

    async def step_observe(self, n: int = 1, observe: Mapping[str, Any] | None = None) -> SteppedObservation:
        res = await self.step(n)
        snap = self.snapshot(self.ticks.tick) if self.snapshot is not None else None
        return SteppedObservation(step=res, snapshot=snap)

    async def observe(self, observe: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        return self.snapshot(self.ticks.tick) if self.snapshot is not None else None


class CountingFrameSource:
    """FrameSource whose frames are flat images whose blue channel encodes the frame number."""

    def __init__(self, width: int = 64, height: int = 36) -> None:
        self.width = width
        self.height = height
        self._ids = itertools.count()

    async def grab(self) -> Frame:
        fid = next(self._ids)
        px = np.zeros((self.height, self.width, 3), dtype=np.uint8)
        px[..., 0] = fid % 256
        px[..., 1] = 64
        return Frame(frame_id=fid, pixels=px, wall=float(fid) / 20.0)


def make_manifest(
    episode_id: str = "ep-test",
    *,
    source: EpisodeSource = EpisodeSource.TEACHER_LOS,
    run_mode: RunMode = RunMode.TRAINING,
    width: int = 64,
    height: int = 36,
    vfov: float = 70.0,
    **kw: Any,
) -> EpisodeManifest:
    if "teacher" not in kw and source in (EpisodeSource.TEACHER_LOS, EpisodeSource.TEACHER_PRIVILEGED, EpisodeSource.DAGGER):
        kw["teacher"] = TeacherInfo(name="test-teacher", los_restricted=source is not EpisodeSource.TEACHER_PRIVILEGED)
    if source is EpisodeSource.DAGGER and "dagger_iteration" not in kw:
        kw["dagger_iteration"] = 0
    return EpisodeManifest(
        episode_id=episode_id,
        source=source,
        run_mode=run_mode,
        ruleset_hash="0" * 64,
        body_kind="sim",
        camera=CameraIntrinsics(width=width, height=height, vfov_deg=vfov),
        **kw,
    )


def practice_label_message(frame: int, boxes: Sequence[dict[str, Any]] = (), **kw: Any) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "schema": LABELS_SCHEMA,
        "frame": frame,
        "wall_ms": 1_791_234_567_890 + frame * 50,
        "mono_ns": 5_000_000_000 + frame * 50_000_000,
        "client_tick": frame,
        "server_tick": frame,
        "fb": [2560, 1440],
        "window": [1280, 720],
        "gui_scale": 2,
        "camera": {"pos": [0.5, 65.62, 0.5], "yaw": 0.0, "pitch": 0.0, "fov": 70.0, "third_person": False},
        "screen": None,
        "hud_hidden": False,
        "paused": False,
        "dropped": 0,
        "boxes": list(boxes),
    }
    msg.update(kw)
    return msg
