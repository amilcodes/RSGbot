"""Synchronous tick stepping (``Channel.SYNC_STEPPING``, TRAINING only).

Synchronous stepping freezes the game's tick loop and advances it N ticks on request, so a
slow learner (a 0.5-2B policy, a teacher query, a DAgger relabel) never falls behind real
time. It is banned at run time (``DECLARED_BANS``: no tick-rate or game-time manipulation)
and granted only to TRAINING / TRAINER (``rsg.core.ruleset.GRANTS``).

* :class:`SyncStepper` is the interface every stepping backend implements: the
  rsg-practice mod's ``tick.*`` API (:class:`PracticeTickStepper`, over any
  :class:`~rsg.training.label_source.OracleSession`), the planned 1.16.1 relay
  (``rsg.training.relay``), or an exact simulator stepper.
* Every backend is a :class:`SyncStepperAdapter` (a ``PrivilegedAdapter`` requiring a
  ``SYNC_STEPPING`` token). The only code that mints that token is
  :class:`rsg.training.training_mode.TrainingMode`, which refuses any ruleset other than
  TRAINING / TRAINER.

Wire schemas follow PROTOCOL.md section 11 (``TickStatus``, ``StepResult``); unknown fields
are ignored and missing values stay ``None``.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.errors import RsgError, Unavailable
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter

from .label_source import OracleSession, oracle_error_code, raise_for_oracle_error

COMPONENT = "training.sync_stepping"


class SteppingConflict(RsgError):
    """The backend refused a step in its current state (not frozen, a menu pauses the game, aborted)."""


class TickStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    frozen: bool
    tps: float | None = None
    stepping: bool | None = None
    pending_steps: int | None = None
    server_tick: int | None = None
    client_tick: int | None = None
    gate: str | None = None  # refusal code of the TICK gate, None when allowed


class StepResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    stepped: int = Field(ge=0)
    server_tick: int | None = None
    world_time: int | None = None
    client_tick: int | None = None
    wall_ms_elapsed: float | None = None
    requested: int | None = None  # 11.1: ticks asked for
    lockstep: bool | None = None  # 11.1: client ticks ran with the server ticks
    degraded_ticks: int | None = Field(default=None, ge=0)  # 11.1: ticks run server-only (client absent / stalled)
    frame: int | None = None  # 11.1 with await_frame: the first frame presented after the last tick (mod render counter)


class SteppedObservation(BaseModel):
    """A step plus the privileged snapshot taken in the same frozen state (teacher data only)."""

    model_config = ConfigDict(frozen=True)

    step: StepResult
    snapshot: dict[str, Any] | None = None
    snapshot_error: str | None = None  # the mod's reason when the snapshot failed (snapshot is then None)


@runtime_checkable
class SyncStepper(Protocol):
    """Freeze, step and observe the game's ticks."""

    max_step: int

    async def status(self) -> TickStatus: ...

    async def freeze(self) -> TickStatus: ...

    async def unfreeze(self) -> TickStatus: ...

    async def step(self, n: int = 1) -> StepResult:
        """Advance exactly ``n`` ticks (requires frozen); returns after the n-th tick ends."""
        ...

    async def step_observe(self, n: int = 1, observe: Mapping[str, Any] | None = None) -> SteppedObservation:
        """``step(n)`` then a privileged snapshot in the same frozen state."""
        ...

    async def observe(self, observe: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        """A privileged snapshot of the current frozen state without stepping (a READ op).

        None when the backend has no snapshot source at all; a backend whose snapshot
        FAILED raises instead (a failure is never reported as "no teacher state").
        """
        ...


class SyncStepperAdapter(PrivilegedAdapter):
    """Base class for stepping backends: construction requires a ``SYNC_STEPPING`` token."""

    REQUIRED_CHANNELS = (Channel.SYNC_STEPPING,)

    def __init__(self, *tokens: CapabilityToken, max_step: int = 64) -> None:
        super().__init__(*tokens)
        if max_step < 1:
            raise ValueError("max_step must be >= 1")
        self.max_step = max_step

    def _check_n(self, n: int) -> None:
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= self.max_step:
            raise ValueError(f"step count must be an int in 1..{self.max_step}, got {n!r}")


class PracticeTickStepper(SyncStepperAdapter):
    """:class:`SyncStepper` over the rsg-practice mod's ``tick.*`` ops (PROTOCOL.md section 11).

    Every step is sent with ``lockstep: true`` and, by default, ``await_frame: true``: the
    reply then arrives only after the client presented the first frame that shows the last
    stepped tick, so a capture taken after the reply shows that tick (exact action/frame
    pairing), and the reply's ``frame`` is that frame's render counter. A step with
    ``degraded_ticks > 0`` (ticks run server-only because the client was absent or stalled)
    is refused as ``Unavailable``: the recorded frames would not match the world.

    Mod gate refusals (``tick_disabled``, ``not_integrated``, ``dev_mode_off``,
    ``cheats_disabled``, ``ruleset_run`` ...) become ``NotConfigured``; ``conflict`` becomes
    :class:`SteppingConflict`; anything else is ``Unavailable``.
    """

    def __init__(
        self,
        session: OracleSession,
        *tokens: CapabilityToken,
        max_step: int = 64,
        timeout_ms: int = 60_000,
        await_frame: bool = True,
    ) -> None:
        super().__init__(*tokens, max_step=max_step)
        self._session = session
        self._timeout_ms = timeout_ms
        self.await_frame = await_frame

    def _step_args(self, n: int) -> dict[str, Any]:
        return {"n": n, "wait": True, "timeout_ms": self._timeout_ms, "lockstep": True, "await_frame": self.await_frame}

    def _check_step(self, res: StepResult, n: int) -> StepResult:
        if res.stepped != n:
            raise Unavailable(f"{COMPONENT}: asked for {n} ticks, the mod stepped {res.stepped}")
        if res.degraded_ticks:
            raise Unavailable(f"{COMPONENT}: {res.degraded_ticks} of {n} ticks ran server-only (client absent or stalled); frames would not match")
        if res.lockstep is False:
            raise Unavailable(f"{COMPONENT}: the mod stepped without lockstep; the client player did not advance")
        if self.await_frame and res.frame is None:
            raise Unavailable(f"{COMPONENT}: await_frame was requested but the reply names no presented frame")
        return res

    async def _call(self, op: str, args: Mapping[str, Any] | None, what: str) -> Any:
        try:
            return await self._session.call(op, dict(args or {}))
        except Exception as exc:  # noqa: BLE001 - translated below
            if oracle_error_code(exc) == "conflict":
                raise SteppingConflict(f"{op}: {exc}") from exc
            raise_for_oracle_error(exc, COMPONENT, what)

    async def status(self) -> TickStatus:
        return TickStatus.model_validate(await self._call("tick.status", None, "tick.status"))

    async def freeze(self) -> TickStatus:
        st = TickStatus.model_validate(await self._call("tick.freeze", None, "freezing ticks"))
        if not st.frozen:
            raise Unavailable(f"{COMPONENT}: tick.freeze answered but the game reports frozen=false")
        return st

    async def unfreeze(self) -> TickStatus:
        return TickStatus.model_validate(await self._call("tick.unfreeze", None, "unfreezing ticks"))

    async def step(self, n: int = 1) -> StepResult:
        self._check_n(n)
        res = StepResult.model_validate(await self._call("tick.step", self._step_args(n), "tick.step"))
        return self._check_step(res, n)

    async def step_observe(self, n: int = 1, observe: Mapping[str, Any] | None = None) -> SteppedObservation:
        self._check_n(n)
        args = self._step_args(n)
        args.pop("wait")
        if observe is not None:
            args["observe"] = dict(observe)
        raw = await self._call("tick.step_observe", args, "tick.step_observe")
        if not isinstance(raw, Mapping) or "step" not in raw:
            raise Unavailable(f"{COMPONENT}: malformed tick.step_observe reply")
        step = self._check_step(StepResult.model_validate(raw["step"]), n)
        snap = raw.get("snapshot")
        err = raw.get("snapshot_error")
        if not isinstance(snap, Mapping) and err is None:
            err = "the mod returned no snapshot"
        return SteppedObservation(
            step=step,
            snapshot=dict(snap) if isinstance(snap, Mapping) else None,
            snapshot_error=None if isinstance(snap, Mapping) else str(err),
        )

    async def observe(self, observe: Mapping[str, Any] | None = None) -> dict[str, Any]:
        raw = await self._call("state.snapshot", dict(observe or {}), "state.snapshot")
        if not isinstance(raw, Mapping):
            raise Unavailable(f"{COMPONENT}: malformed state.snapshot reply")
        return dict(raw)
