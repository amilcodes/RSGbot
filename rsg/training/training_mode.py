"""TrainingMode: the gate to synchronous stepping and the stepped training environment.

``TrainingMode`` refuses every ruleset except ``RunMode.TRAINING`` with
``ProcessRole.TRAINER``, and it is the ONLY place in the package that mints a
``Channel.SYNC_STEPPING`` capability token (``tests/training`` checks this statically). A
stepping backend (:class:`~rsg.training.stepping.SyncStepperAdapter`) cannot be built
without that token, so stepping exists only inside a TRAINING process:

    mode = TrainingMode(ruleset)                                   # TRAINING / TRAINER or refused
    stepper = mode.sync_stepper(lambda tok: PracticeTickStepper(session, tok))
    async with mode.env(body, stepper) as env:                     # freezes; unfreezes on exit
        t0 = await env.reset()
        t1 = await env.step(ActionChunk.of(action))                 # apply tick 1, step 1, ...

Each tick of an :class:`~rsg.training.actions.ActionChunk` is applied and then exactly one
tick is stepped, so the recorded action/frame pairs have exact tick semantics. The
practice backend steps with ``await_frame`` so the capture after a step shows that tick;
with ``frame_tag_scale`` set, the captured frame's tag is checked against the step's
presented frame and a stale capture is refused. On the last tick of the chunk the
backend's privileged snapshot is taken in the same frozen state (``reset`` takes one
without stepping), for the teacher and the scorer, never for the student.

The student's observation is filtered by provenance: only pixel and pixel-derived readings
(``PIXEL_PROVENANCES | DERIVED_PROVENANCES``) reach ``Transition.observation``; readings
from a HybridBody / StateBody / SimBody state channel are dropped and listed in
``Transition.dropped_channels``. A body primitive that fails is reported per transition
(``Transition.apply_failures``), so recorders never claim an action that did not happen.

Process guards already refuse ``rsg.training`` in a ruleset AGENT process; this class is
the second, data-level lock.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict

from rsg.core.body import FrameSource, KeyState, LookMode, PrimitiveResult
from rsg.core.errors import ContractViolation, RulesetViolation, Unavailable
from rsg.core.observation import Frame, Observation
from rsg.core.provenance import DERIVED_PROVENANCES, PIXEL_PROVENANCES, Provenance
from rsg.core.ruleset import CapabilityToken, Channel, ProcessRole, Ruleset, RunMode, active_ruleset

from .actions import ActionChunk, PolicyAction
from .practice_labels import decode_frame_tag
from .stepping import StepResult, SyncStepperAdapter
from .teacher import TeacherState

S = TypeVar("S", bound=SyncStepperAdapter)
T = TypeVar("T")

DEFAULT_OBSERVE: dict[str, Any] = {"entities_radius": 32, "include": ["player", "world", "entities", "dragon", "tick"]}
"""``state.snapshot`` arguments used on the last tick of each chunk (PROTOCOL.md section 6)."""

STUDENT_PROVENANCES: frozenset[Provenance] = PIXEL_PROVENANCES | DERIVED_PROVENANCES
"""Reading provenances a pixel student may see; everything else is teacher-side."""

Failure = tuple[str, str | None]


def student_view(obs: Observation, allowed: frozenset[Provenance] = STUDENT_PROVENANCES) -> tuple[Observation, tuple[str, ...]]:
    """``obs`` without readings / extras whose provenance is not ``allowed``; plus what was dropped."""
    readings = {ch: r for ch, r in obs.readings.items() if r.provenance in allowed}
    extras = {k: r for k, r in obs.extras.items() if r.provenance in allowed}
    dropped = tuple(sorted([ch.value for ch in obs.readings if ch not in readings] + [k for k in obs.extras if k not in extras]))
    if not dropped:
        return obs, ()
    return obs.model_copy(update={"readings": readings, "extras": extras}), dropped


class TrainingMode:
    """Holds the TRAINING ruleset and mints training-only capability tokens."""

    def __init__(self, ruleset: Ruleset | None = None) -> None:
        rs = ruleset if ruleset is not None else active_ruleset()
        if rs is None:
            raise RulesetViolation("TrainingMode needs a TRAINING ruleset (none given and none installed)")
        if rs.mode is not RunMode.TRAINING:
            raise RulesetViolation(f"TrainingMode refuses mode {rs.mode.value!r}: synchronous stepping exists only in TRAINING")
        if rs.role is not ProcessRole.TRAINER:
            raise RulesetViolation(f"TrainingMode refuses role {rs.role.value!r}: only the TRAINER role trains")
        active = active_ruleset()
        if active is not None and active != rs:
            raise RulesetViolation("TrainingMode was given a ruleset other than the installed one")
        self._ruleset = rs

    @property
    def ruleset(self) -> Ruleset:
        return self._ruleset

    def token(self, channel: Channel) -> CapabilityToken:
        """A capability token for a training channel other than SYNC_STEPPING."""
        if channel is Channel.SYNC_STEPPING:
            raise ContractViolation("SYNC_STEPPING tokens are minted only for a stepping backend (TrainingMode.sync_stepper)")
        return self._ruleset.require(channel)

    def sync_stepper(self, factory: Callable[[CapabilityToken], S]) -> S:
        """Build a stepping backend with this process's SYNC_STEPPING token."""
        stepper = factory(self._ruleset.require(Channel.SYNC_STEPPING))
        if not isinstance(stepper, SyncStepperAdapter):
            raise ContractViolation("stepping backends must subclass rsg.training.stepping.SyncStepperAdapter")
        return stepper

    def with_token(self, channel: Channel, factory: Callable[[CapabilityToken], T]) -> T:
        """Build any other privileged training adapter (label sources, teacher clients ...)."""
        return factory(self.token(channel))

    def env(
        self,
        body: "ActionTarget",
        stepper: SyncStepperAdapter,
        *,
        observe: Mapping[str, Any] | None = DEFAULT_OBSERVE,
        capture: bool = True,
        snapshot_parser: Callable[[dict[str, Any]], TeacherState] | None = TeacherState.from_practice_snapshot,
        frames: FrameSource | None = None,
        student_provenances: frozenset[Provenance] = STUDENT_PROVENANCES,
        frame_tag_scale: float | None = None,
    ) -> "SteppedEnv":
        return SteppedEnv(
            self, body, stepper, observe=observe, capture=capture, snapshot_parser=snapshot_parser, frames=frames,
            student_provenances=student_provenances, frame_tag_scale=frame_tag_scale,
        )


@runtime_checkable
class ActionTarget(Protocol):
    """The body surface the stepped environment drives (``ComposedBody`` satisfies it)."""

    async def set_keys(self, keys: KeyState) -> PrimitiveResult: ...

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode = LookMode.ABS) -> PrimitiveResult: ...

    async def select_slot(self, slot: int) -> PrimitiveResult: ...

    async def drop(self, stack: bool = False) -> PrimitiveResult: ...

    async def swap_offhand(self) -> PrimitiveResult: ...

    async def open_inventory(self) -> PrimitiveResult: ...

    async def close_screen(self) -> PrimitiveResult: ...

    async def release_all(self) -> PrimitiveResult: ...

    async def capture(self) -> Observation: ...


class ActionApplier:
    """Turns one :class:`PolicyAction` into body calls for one tick.

    Held keys are re-sent only when they change; the camera is a relative look; hotbar,
    drop, swap-offhand and the inventory toggle are single presses. Cursor positions are
    recorded in teacher episodes but cannot be replayed through the Body protocol, so an
    action carrying ``cursor_px`` is refused rather than silently dropped.

    The applier's model of the game (held keys, inventory open) changes only when the body
    reports success, so a refused ``set_keys`` is re-sent next tick and a refused
    ``open_inventory`` does not flip the toggle. :meth:`apply` returns that tick's failures.
    """

    def __init__(self, body: ActionTarget) -> None:
        self._body = body
        self._keys: KeyState | None = None
        self.inventory_open = False
        self.failures: list[Failure] = []

    def _note(self, name: str, res: PrimitiveResult, tick: list[Failure]) -> bool:
        if not res.ok:
            tick.append((name, res.reason))
            self.failures.append((name, res.reason))
        return res.ok

    async def apply(self, action: PolicyAction) -> tuple[Failure, ...]:
        """Apply one tick's action; returns the primitives that failed (empty when all ran)."""
        if action.cursor_px is not None:
            raise ContractViolation("cursor replay needs a cursor-capable actuator (the 1.16.1 relay); not supported by the Body protocol")
        tick: list[Failure] = []
        if action.keys != self._keys:
            if self._note("set_keys", await self._body.set_keys(action.keys), tick):
                self._keys = action.keys
            else:
                self._keys = None  # unknown: re-send next tick
        if action.d_yaw != 0.0 or action.d_pitch != 0.0:
            self._note("look", await self._body.look(action.d_yaw, action.d_pitch, LookMode.REL), tick)
        if action.hotbar is not None:
            self._note("select_slot", await self._body.select_slot(action.hotbar), tick)
        if action.drop:
            self._note("drop", await self._body.drop(False), tick)
        if action.swap_offhand:
            self._note("swap_offhand", await self._body.swap_offhand(), tick)
        if action.inventory:
            if self.inventory_open:
                if self._note("close_screen", await self._body.close_screen(), tick):
                    self.inventory_open = False
            elif self._note("open_inventory", await self._body.open_inventory(), tick):
                self.inventory_open = True
        return tuple(tick)

    async def release(self) -> None:
        self._keys = None
        await self._body.release_all()


class Transition(BaseModel):
    """What one environment step produced."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    index: int
    chunk: ActionChunk | None  # None for the reset transition
    step: StepResult | None  # last tick's step result (None for reset)
    ticks: int  # ticks advanced by this transition
    observation: Observation | None  # the student's input (pixel and pixel-derived readings only)
    frame: Frame | None = None  # the student's input (pixels), when a frame source is attached
    snapshot: dict[str, Any] | None = None  # raw privileged snapshot (teacher / scorer only)
    teacher: TeacherState | None = None  # parsed snapshot (PRIVILEGED)
    apply_failures: tuple[Failure, ...] = ()  # body primitives that failed while applying the chunk
    dropped_channels: tuple[str, ...] = ()  # non-pixel readings removed from the student's observation
    frame_tag: int | None = None  # decoded frame tag of ``frame`` (when tag checking is on)

    @property
    def applied(self) -> bool:
        """True when every primitive of the chunk ran (the chunk is what was executed)."""
        return not self.apply_failures


class SteppedEnv:
    """A frozen-tick environment over a body and a stepping backend (TRAINING only)."""

    def __init__(
        self,
        mode: TrainingMode,
        body: ActionTarget,
        stepper: SyncStepperAdapter,
        *,
        observe: Mapping[str, Any] | None = DEFAULT_OBSERVE,
        capture: bool = True,
        snapshot_parser: Callable[[dict[str, Any]], TeacherState] | None = TeacherState.from_practice_snapshot,
        frames: FrameSource | None = None,
        student_provenances: frozenset[Provenance] = STUDENT_PROVENANCES,
        frame_tag_scale: float | None = None,
    ) -> None:
        if not isinstance(mode, TrainingMode):
            raise ContractViolation("SteppedEnv is created through TrainingMode.env")
        self._mode = mode
        self._body = body
        self._stepper = stepper
        self._observe = dict(observe) if observe is not None else None
        self._capture = capture
        self._parse = snapshot_parser
        self._frames = frames
        self._student_provenances = frozenset(student_provenances)
        self._frame_tag_scale = frame_tag_scale
        if frame_tag_scale is not None and frames is None:
            raise ContractViolation("frame tag checking needs a frame source")
        self._applier = ActionApplier(body)
        self._frozen = False
        self._index = 0
        self.total_ticks = 0

    @property
    def frozen(self) -> bool:
        return self._frozen

    @property
    def applier(self) -> ActionApplier:
        return self._applier

    async def __aenter__(self) -> "SteppedEnv":
        await self._stepper.freeze()
        self._frozen = True
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Release every key, then unfreeze (always attempted, even after an error)."""
        try:
            await self._applier.release()
        finally:
            if self._frozen:
                self._frozen = False
                await self._stepper.unfreeze()

    def _need_frozen(self) -> None:
        if not self._frozen:
            raise ContractViolation("the stepped environment is not frozen (use 'async with mode.env(...)')")

    async def _observe_student(self) -> tuple[Frame | None, Observation | None, tuple[str, ...]]:
        frame = await self._frames.grab() if self._frames is not None else None
        obs = await self._body.capture() if self._capture else None
        dropped: tuple[str, ...] = ()
        if obs is not None:
            obs, dropped = student_view(obs, self._student_provenances)
        return frame, obs, dropped

    def _check_frame_tag(self, frame: Frame | None, step: StepResult | None) -> int | None:
        if self._frame_tag_scale is None or frame is None:
            return None
        tag = decode_frame_tag(frame.pixels, self._frame_tag_scale)
        if tag is None:
            raise Unavailable("training.stepped_env: frame tag checking is on but the captured frame carries no readable tag")
        if step is not None and step.frame is not None:
            behind = (tag - (step.frame & 0xFFFFFFFF)) & 0xFFFFFFFF
            if behind >= 0x80000000:
                raise Unavailable(
                    f"training.stepped_env: captured frame {tag} predates the frame {step.frame} presented after the step (stale capture)"
                )
        return tag

    def _teacher(self, snapshot: dict[str, Any] | None) -> TeacherState | None:
        return self._parse(snapshot) if (snapshot is not None and self._parse is not None) else None

    async def reset(self) -> Transition:
        """Observe the current frozen state without stepping (a snapshot too, when observing)."""
        self._need_frozen()
        snapshot = await self._stepper.observe(self._observe) if self._observe is not None else None
        frame, obs, dropped = await self._observe_student()
        tag = self._check_frame_tag(frame, None)
        self._index = 0
        return Transition(
            index=0, chunk=None, step=None, ticks=0, observation=obs, frame=frame,
            snapshot=snapshot, teacher=self._teacher(snapshot), dropped_channels=dropped, frame_tag=tag,
        )

    async def step(self, chunk: ActionChunk) -> Transition:
        """Apply each tick's action and step one tick; observe after the last tick.

        A failed snapshot raises ``Unavailable`` (never reported as a teacher abstention).
        Body primitive failures are returned on the transition, not raised.
        """
        self._need_frozen()
        last: StepResult | None = None
        snapshot: dict[str, Any] | None = None
        failures: list[Failure] = []
        for i, action in enumerate(chunk.actions):
            failures.extend(await self._applier.apply(action))
            if i == chunk.ticks - 1 and self._observe is not None:
                so = await self._stepper.step_observe(1, self._observe)
                last, snapshot = so.step, so.snapshot
                if so.snapshot_error is not None:
                    raise Unavailable(f"training.stepped_env: the privileged snapshot failed after the step ({so.snapshot_error})")
            else:
                last = await self._stepper.step(1)
        frame, obs, dropped = await self._observe_student()
        tag = self._check_frame_tag(frame, last)
        self._index += 1
        self.total_ticks += chunk.ticks
        return Transition(
            index=self._index, chunk=chunk, step=last, ticks=chunk.ticks, observation=obs, frame=frame,
            snapshot=snapshot, teacher=self._teacher(snapshot), apply_failures=tuple(failures),
            dropped_channels=dropped, frame_tag=tag,
        )
