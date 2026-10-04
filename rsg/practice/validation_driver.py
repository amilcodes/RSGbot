"""The rsg-practice mod driver of the validation module (``rsg.validation.driver.ValidationDriver``).

The validation harness (VALIDATION / VALIDATOR) uses this driver on an integrated
single-player practice world:

* **Experiments.** A scenario whose experiment the mod implements *self-contained* runs
  entirely in-game (:func:`experiment_claim`: automatic experiments, and semi-automatic ones
  a human operator performs; observe-only experiments and those whose measured half is done
  by the Python side, such as V10's pie-chart reads or V20's frame diffs, run their Python
  procedure instead, optionally with :meth:`PracticeModDriver.start_observer` recording the
  mod's ground truth alongside):
  ``validate.run {experiment, params, operator, wait: false}``, then the
  ``validate_finished`` push carries the ``rsg-practice/validation-result@1`` document,
  which becomes a :class:`~rsg.validation.results.ScenarioRun` through
  ``ScenarioRun.from_practice_result``. "The mod measures; Python decides": the harness
  applies each fact's pass criterion. If the session drops while an experiment runs, the
  driver reconnects and recovers the result through ``validate.results`` and the result
  file; it never builds a run from anything else.
* **World and subject.** ``world.command`` (``COMMANDS``), ``state.world`` for time and the
  world (seed only with a ``SEED`` token), ``state.player`` for :class:`PlayerProbe`.
  ``INTEGRATED_WORLD`` is claimed only when the mod reports a non-dedicated server (menus
  freeze it, the F3 spawn-cap line exists: V09, V10, V20). :meth:`game_version` is the
  oracle hello's ``minecraft_version`` (the client refuses any session that is not 1.16.1).
* **Pauses** go through :meth:`pause_controller` (the core ``PauseController`` over the
  subject body and its clock), never through raw ``pause``/``resume``.
* **Optional attachments** (as on the RCON driver): a subject ``Body`` (PixelBody on the
  same client) for ``BODY_ACTIONS`` / ``PAUSE``, a frame source, a client perception body
  for ``CLIENT_OVERLAY``, the user's jar data pack, and ``operator`` for semi-automatic
  runs (``validate.mark``).

Transient oracle failures (including malformed frames and ``busy``) surface as
:class:`PracticeDriverError`, a subclass of the validation module's ``RconError`` so the
harness reports the scenario as ``error`` instead of crashing; gate refusals (and the
``ruleset_run`` sentinel) stay ``NotConfigured`` and are reported ``not_configured``.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, ClassVar, Literal, Mapping, TypeVar

from rsg.core.assets import GameDataSource
from rsg.core.availability import Availability, HealthReport, untested
from rsg.core.body import Body, BodyKind, FrameSource, LookMode, PrimitiveResult
from rsg.core.clock import GameClock, PauseController, PauseVariant
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.events import Event
from rsg.core.observation import Frame, ObsChannel, Observation
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, active_ruleset
from rsg.core.units import Dimension
from rsg.core.version import GAME_VERSION, TICKS_PER_SECOND
from rsg.validation.commands import CommandReply
from rsg.validation.driver import BodyAction, DriverCapability, PlayerProbe, ValidationDriver
from rsg.validation.errors import GameVersionUnverified, RconError, ReplyParseError
from rsg.validation.results import PRACTICE_RESULT_SCHEMA, ScenarioRun, WorldInfo

from .client import PracticeOracleClient
from .errors import PracticeDisconnected, PracticeNotEnabled, PracticeOracleError, PracticeProtocolError, PracticeTimeout
from .events import PracticeExperimentFinished
from .protocol import PushChannel, finite_number, int_or_none, redact_seed

Sleep = Callable[[float], Awaitable[None]]
T = TypeVar("T")

OPERATORS: frozenset[str] = frozenset({"agent", "human"})
"""``validate.run`` operator values (PROTOCOL.md section 10)."""

PYTHON_SIDE_EXPERIMENTS: frozenset[str] = frozenset({"v09_entity_counter", "v10_pie_chart", "v18_water_trap", "v20_pause_frame"})
"""Mod experiments whose measured half is done by the Python procedure (experiments.json:
V09/V10 read the client F3 / pie chart, V18 is operator-built, V20 diffs frames across pauses)."""

PYTHON_SIDE_MARKER = "python side"
"""Text in an experiment's ``measures`` that marks a Python-side measurement (future entries)."""

SESSION_LOSS_CODES: frozenset[str] = frozenset({"busy"})
"""Generic oracle error codes that mean "this session is gone", handled like a disconnect."""


def experiment_claim(entry: Mapping[str, Any], *, human_operator: bool) -> str | None:
    """``None`` when the mod's experiment is self-contained in-game (the driver runs it), else why not.

    The validation scenario takes the experiment path whenever the driver claims it, and that
    path only waits for ``validate_finished``. So only experiments the mod measures entirely
    on its own are claimed: automatic ones, and semi-automatic ones a human operator performs
    (``human_operator``). Observe-only experiments, those whose ``measures`` say the Python
    side does part of the measurement, and semi-automatic experiments the *agent* performs
    run their Python procedure instead.
    """
    eid = str(entry.get("id") or "")
    if entry.get("implemented") is not True:
        return "not implemented by this mod build"
    mode = entry.get("mode")
    if mode == "not_applicable":
        return "not applicable in-game"
    if mode == "observe_only":
        return "observe-only: the mod records ground truth while the Python procedure (or an operator) does the measured part"
    if eid in PYTHON_SIDE_EXPERIMENTS or PYTHON_SIDE_MARKER in str(entry.get("measures") or "").lower():
        return "part of the measurement is done by the Python side (its procedure runs instead)"
    if mode == "semi_automatic":
        if entry.get("operator") == "agent":
            return "semi-automatic with the agent as operator: the Python procedure performs the actions"
        if not human_operator:
            return "semi-automatic: needs a human operator attached to the driver (operator=True)"
        return None
    if mode == "automatic":
        return None
    return f"unknown experiment mode {mode!r}"


class PracticeDriverError(RconError):
    """A transient failure of the practice oracle during a validation scenario.

    Subclasses ``rsg.validation.errors.RconError`` (an ``Unavailable``) only so the
    validation harness, which catches RconError for "the world link failed", reports the
    scenario as ``error``. ``code`` is the protocol code of the underlying failure.
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def _dimension(raw: Any) -> Dimension | None:
    if not isinstance(raw, str):
        return None
    try:
        return Dimension(raw)
    except ValueError:
        return None


def _vec3(raw: Any) -> tuple[float, float, float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None
    vals = [finite_number(v) for v in raw]
    if any(v is None for v in vals):
        return None
    return (vals[0], vals[1], vals[2])  # type: ignore[return-value]


def _block(raw: Any) -> tuple[int, int, int] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None
    vals = [int_or_none(v) for v in raw]
    if any(v is None for v in vals):
        return None
    return (vals[0], vals[1], vals[2])  # type: ignore[return-value]


def probe_from_player_state(name: str, d: Mapping[str, Any] | None) -> PlayerProbe:
    """``PlayerState`` (PROTOCOL.md 6.1) -> :class:`PlayerProbe`; unknown fields stay ``None``."""
    if d is None:
        return PlayerProbe(name=name)
    spawn = d.get("spawn_point") if isinstance(d.get("spawn_point"), Mapping) else None
    sleeping = d.get("sleeping")
    return PlayerProbe(
        name=str(d.get("name") or name),
        health=finite_number(d.get("health")),
        max_health=finite_number(d.get("max_health")),
        absorption=finite_number(d.get("absorption")),
        food=int_or_none(d.get("food")),
        pos=_vec3(d.get("pos")),
        dimension=_dimension(d.get("dimension")),
        spawn=_block(spawn.get("pos")) if spawn else None,
        spawn_dimension=_dimension(spawn.get("dimension")) if spawn else None,
        sleeping=sleeping if isinstance(sleeping, bool) else None,
    )


@untested("written against PROTOCOL.md and checked with rsg.practice.testing.FakePracticeServer; never run on a live practice world")
class PracticeModDriver(ValidationDriver):
    """Validation driver over the rsg-practice oracle (integrated practice world)."""

    name: ClassVar[str] = "rsg_practice"

    def __init__(
        self,
        client: PracticeOracleClient,
        *,
        player: str | None = None,
        body: Body | None = None,
        clock: GameClock | None = None,
        frames: FrameSource | None = None,
        overlay: Body | None = None,
        data: GameDataSource | None = None,
        operator: bool = False,
        experiment_timeout_s: float = 4 * 3600.0,
        poll_interval_s: float = 0.05,
        stall_factor: float = 4.0,
        reconnect_attempts: int = 3,
        param_policy: Literal["declared", "all"] = "declared",
        publish: Callable[[Event], Any] | None = None,
        sleep: Sleep = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self._player = player
        self.body = body
        self.clock = clock
        self.frames = frames
        self.overlay = overlay
        self.data = data
        self.operator = operator
        self.experiment_timeout_s = experiment_timeout_s
        self.poll_interval_s = poll_interval_s
        self.stall_factor = stall_factor
        self.reconnect_attempts = reconnect_attempts
        self.param_policy = param_policy
        self._publish = publish
        self._sleep = sleep
        self._monotonic = monotonic
        self._experiments: dict[str, dict[str, Any]] = {}
        self._observers: dict[str, tuple[str, str | None, tuple[str, ...]]] = {}
        self._pause_clock: GameClock | None = None
        self._dedicated: bool | None = None
        self._started = False
        self._body_started = False
        self.samples_seen: dict[str, int] = {}
        self._remove_listener = client.add_listener(PushChannel.VALIDATE.value, self._on_validate_push)

    # -- capabilities -----------------------------------------------------------------------------------------
    def capabilities(self) -> frozenset[DriverCapability]:
        caps = {DriverCapability.PLAYER_STATE, DriverCapability.GROUND_TRUTH}
        if self.client.holds(Channel.COMMANDS):
            caps.add(DriverCapability.COMMANDS)
            if self.claimed_experiments:
                caps.add(DriverCapability.EXPERIMENTS)
        if self._dedicated is False:
            caps.add(DriverCapability.INTEGRATED_WORLD)
        if self.body is not None:
            caps.add(DriverCapability.BODY_ACTIONS)
            if self.body.capabilities.can_pause:
                caps.add(DriverCapability.PAUSE)
        if self.frames is not None:
            caps.add(DriverCapability.FRAMES)
        if self.overlay is not None and ObsChannel.F3 in self.overlay.capabilities.channels and self.overlay.kind in (BodyKind.PIXEL, BodyKind.HYBRID):
            caps.add(DriverCapability.CLIENT_OVERLAY)
        if self.data is not None:
            caps.add(DriverCapability.GAME_DATA)
        if self.operator:
            caps.add(DriverCapability.OPERATOR)
        return frozenset(caps)

    def availability(self) -> HealthReport:
        r = self.client.availability()
        comp = "validation.driver.rsg_practice"
        if r.availability not in (Availability.AVAILABLE, Availability.DEGRADED):
            return HealthReport(component=comp, availability=r.availability, detail=r.detail, enable_hint=r.enable_hint)
        return HealthReport(component=comp, availability=r.availability, detail=", ".join(sorted(c.value for c in self.capabilities())))

    @property
    def player(self) -> str:
        if self._player is None:
            raise self._missing(DriverCapability.PLAYER_STATE)
        return self._player

    @property
    def experiments(self) -> dict[str, dict[str, Any]]:
        """Implemented experiments by id (``validate.list``; loaded by :meth:`start`)."""
        return dict(self._experiments)

    @property
    def claimed_experiments(self) -> frozenset[str]:
        """Experiments this driver runs in-game for the harness (:func:`experiment_claim`)."""
        return frozenset(e for e, entry in self._experiments.items() if experiment_claim(entry, human_operator=self.operator) is None)

    @property
    def experiment_exclusions(self) -> dict[str, str]:
        """Implemented experiments left to the Python procedure, with the reason."""
        out: dict[str, str] = {}
        for e, entry in self._experiments.items():
            why = experiment_claim(entry, human_operator=self.operator)
            if why is not None:
                out[e] = why
        return out

    # -- lifecycle --------------------------------------------------------------------------------------------
    async def _guard(self, what: str, aw: Awaitable[T]) -> T:
        """Await ``aw``; oracle failures become :class:`PracticeDriverError` (refusals stay NotConfigured)."""
        try:
            return await aw
        except NotConfigured:
            raise
        except PracticeOracleError as exc:
            raise PracticeDriverError(f"rsg-practice {what} failed: {exc}", code=exc.code) from exc

    async def _oracle(self, op: str, args: Mapping[str, Any] | None = None, **kw: Any) -> Any:
        return await self._guard(op, self.client.request(op, args, **kw))

    async def _subscribe_validate(self) -> None:
        await self._guard("subscribe", self.client.subscribe([PushChannel.VALIDATE.value], queue=False))

    async def start(self) -> WorldInfo:
        """Connect, subscribe to ``validate``, load the experiment table and the subject's name."""
        await self._guard("connect", self.client.connect())
        await self._subscribe_validate()
        listing = await self._oracle("validate.list")
        self._experiments = {
            str(e["id"]): dict(e)
            for e in (listing or [])
            if isinstance(e, Mapping) and e.get("id") and e.get("implemented") is True and e.get("mode") != "not_applicable"
        }
        info = await self.world_info()
        if self._player is None:
            p = await self._oracle("state.player", {"inventory": False})
            if isinstance(p, Mapping) and isinstance(p.get("name"), str):
                self._player = p["name"]
        if self.body is not None and not self._body_started:
            await self.body.start()
            self._body_started = True
            if self.clock is not None and not self.clock.started:
                self.clock.start()
        self._started = True
        return info

    async def stop(self) -> None:
        try:
            if self.body is not None and self._body_started:
                await self.body.stop()
        finally:
            self._body_started = False
            self._remove_listener()
            await self.client.close()

    # -- world ------------------------------------------------------------------------------------------------
    async def command(self, command: str) -> CommandReply:
        if not self.client.holds(Channel.COMMANDS):
            raise self._missing(DriverCapability.COMMANDS)
        try:
            res = await self.client.world_command(command)
        except NotConfigured:
            raise
        except PracticeOracleError as exc:
            raise PracticeDriverError(f"world.command {command!r} failed: {exc}", code=exc.code) from exc
        return CommandReply(command=command, text=res.text)

    async def _world(self) -> Mapping[str, Any]:
        w = await self._oracle("state.world")
        if not isinstance(w, Mapping):
            raise ReplyParseError("state.world", json.dumps(w))
        self._dedicated = w.get("dedicated") if isinstance(w.get("dedicated"), bool) else self._dedicated
        return w

    async def game_time(self) -> int:
        w = await self._world()
        t = int_or_none(w.get("world_time"))
        if t is None:
            raise ReplyParseError("world_time", json.dumps(dict(w)))
        return t

    async def wait_ticks(self, ticks: int) -> None:
        """Wait until world time advanced ``ticks``; a paused or frozen world raises instead of hanging."""
        if ticks <= 0:
            return
        start = await self.game_time()
        target = start + ticks
        deadline = self._monotonic() + max(2.0, ticks / TICKS_PER_SECOND * self.stall_factor)
        while True:
            await self._sleep(min(self.poll_interval_s, max(0.0, (target - start) / TICKS_PER_SECOND)))
            now = await self.game_time()
            if now >= target:
                return
            if self._monotonic() > deadline:
                raise PracticeDriverError(f"world time stalled (paused or frozen?): wanted tick {target}, still at {now}", code="stalled")

    async def game_version(self) -> tuple[str, str]:
        """``(version, source)`` from the oracle hello (the client refuses any session that is not 1.16.1)."""
        try:
            hello = await self._guard("connect", self.client.connect())
        except PracticeNotEnabled as exc:
            if exc.code == "version_mismatch":
                raise GameVersionUnverified(self.name, str(exc)) from exc
            raise
        if hello.minecraft_version is None:
            raise GameVersionUnverified(self.name, "the practice oracle's hello carries no minecraft_version")
        if hello.minecraft_version != GAME_VERSION:  # _check_hello already refuses this; never assume
            raise GameVersionUnverified(self.name, f"the practice instance runs Minecraft {hello.minecraft_version}, not {GAME_VERSION}")
        return hello.minecraft_version, f"rsg-practice oracle hello (mod {hello.mod_version}, session {hello.session})"

    async def world_info(self) -> WorldInfo:
        w = await self._world()
        seed = int_or_none(w.get("seed"))  # None unless the client holds a SEED token
        diff = w.get("difficulty")
        return WorldInfo(seed=seed, difficulty=str(diff).lower() if isinstance(diff, str) else None, level_name=w.get("level_name") if isinstance(w.get("level_name"), str) else None)

    # -- subject ------------------------------------------------------------------------------------------------
    async def probe_player(self) -> PlayerProbe:
        args: dict[str, Any] = {"inventory": False}
        if self._player is not None:
            args["player"] = self._player
        d = await self._oracle("state.player", args)
        return probe_from_player_state(self._player or "", d if isinstance(d, Mapping) else None)

    async def act(self, action: BodyAction) -> PrimitiveResult:
        if self.body is None:
            raise self._missing(DriverCapability.BODY_ACTIONS)
        b = self.body
        k = action.kind
        if k == "look":
            if action.yaw is None or action.pitch is None:
                raise ValueError("look needs yaw and pitch")
            return await b.look(action.yaw, action.pitch, LookMode.ABS)
        if k == "use":
            return await b.use(action.hold_ticks)
        if k == "attack":
            return await b.attack(action.hold_ticks)
        if k == "select_slot":
            if action.slot is None:
                raise ValueError("select_slot needs slot")
            return await b.select_slot(action.slot)
        if k == "swap_offhand":
            return await b.swap_offhand()
        if k == "release_all":
            return await b.release_all()
        if k == "drop":
            return await b.drop(action.stack)
        if k == "move":
            if action.keys is None or not action.ticks:
                raise ValueError("move needs keys and ticks")
            return await b.move(action.keys, action.ticks)
        if k == "wait":
            return await b.wait_ticks(action.ticks or action.hold_ticks)
        raise ValueError(f"unknown body action {k!r}")

    async def observe(self) -> Observation:
        if DriverCapability.CLIENT_OVERLAY not in self.capabilities():
            raise self._missing(DriverCapability.CLIENT_OVERLAY)
        assert self.overlay is not None
        return await self.overlay.capture()

    async def grab_frame(self) -> Frame:
        if self.frames is None:
            raise self._missing(DriverCapability.FRAMES)
        return await self.frames.grab()

    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        if DriverCapability.PAUSE not in self.capabilities():
            raise self._missing(DriverCapability.PAUSE)
        assert self.body is not None
        return await self.body.pause(variant)

    async def resume(self) -> PrimitiveResult:
        if DriverCapability.PAUSE not in self.capabilities():
            raise self._missing(DriverCapability.PAUSE)
        assert self.body is not None
        return await self.body.resume()

    def pause_controller(self, variant: PauseVariant) -> PauseController:
        """The core :class:`PauseController` over the subject body (the only component that pauses).

        Uses the shared ``clock`` when one was given, else a private :class:`GameClock` that
        still tracks the pause state. Refuses (``RulesetViolation``) when the active ruleset
        does not allow pauses.
        """
        if DriverCapability.PAUSE not in self.capabilities():
            raise self._missing(DriverCapability.PAUSE)
        assert self.body is not None
        clock = self.clock
        if clock is None:
            if self._pause_clock is None:
                self._pause_clock = GameClock()
            clock = self._pause_clock
        ruleset = active_ruleset() or Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
        if not ruleset.pauses_allowed:
            raise RulesetViolation(f"the active ruleset ({ruleset.mode.value}, {ruleset.timing_tier.value} tier) does not allow pauses")
        return PauseController(ruleset, clock, self.body, preferred_variant=variant, pause_frame_validated=True)

    def game_data(self) -> GameDataSource:
        if self.data is None:
            raise self._missing(DriverCapability.GAME_DATA)
        return self.data

    # -- experiments ----------------------------------------------------------------------------------------------
    def supports_experiment(self, experiment: str) -> bool:
        """Whether :meth:`run_experiment` measures ``experiment`` entirely in-game (see :func:`experiment_claim`)."""
        entry = self._experiments.get(experiment)
        return self.client.holds(Channel.COMMANDS) and entry is not None and experiment_claim(entry, human_operator=self.operator) is None

    def _on_validate_push(self, msg: dict[str, Any]) -> None:
        if msg.get("kind") == "validate_sample" and isinstance(msg.get("run_id"), str):
            rid = msg["run_id"]
            self.samples_seen[rid] = self.samples_seen.get(rid, 0) + 1

    async def mark(self, key: str, value: Any = None) -> int:
        """Operator annotation on the running semi-automatic experiment (``done`` finishes it)."""
        if not self.operator:
            raise self._missing(DriverCapability.OPERATOR)
        res = await self._oracle("validate.mark", {"key": key, "value": value})
        n = int_or_none(res.get("marks")) if isinstance(res, Mapping) else None
        return n if n is not None else 0

    async def abort(self, reason: str = "aborted by the validation harness") -> dict[str, Any] | None:
        try:
            res = await self.client.request("validate.abort", {"reason": reason})
        except (PracticeOracleError, PracticeNotEnabled):  # best effort: nothing to abort, or no session
            return None
        return dict(res) if isinstance(res, Mapping) else None

    def experiment_params(self, experiment: str, params: Mapping[str, Any]) -> tuple[dict[str, Any], tuple[str, ...]]:
        """The params sent to the mod and the keys left out.

        Validation scenarios pass their own procedure's parameters (RCON-specific keys such as
        ``origin`` or ``landing_y``). With ``param_policy="declared"`` only keys the mod's
        experiment declares in ``validate.list`` are forwarded, so a same-named key with a
        different meaning never reaches the mod; ``"all"`` forwards everything.
        """
        declared = self._experiments.get(experiment, {}).get("params")
        if self.param_policy == "all" or not isinstance(declared, Mapping) or not declared:
            return dict(params), ()
        sent = {k: v for k, v in params.items() if k in declared}
        return sent, tuple(sorted(k for k in params if k not in declared))

    async def run_experiment(self, experiment: str, params: Mapping[str, Any], *, operator: str | None = None) -> ScenarioRun:
        """Run one self-contained in-game experiment and return its measurements as a :class:`ScenarioRun`."""
        if not self.supports_experiment(experiment):
            raise self._missing(DriverCapability.EXPERIMENTS)
        run_id, result_path, dropped = await self._launch(experiment, params, operator)
        return await self._collect(experiment, run_id, result_path, dropped)

    async def start_observer(self, experiment: str, params: Mapping[str, Any] | None = None, *, operator: str | None = None) -> str:
        """Start a mod experiment that records ground truth while a Python procedure measures; returns its run id.

        For the experiments :func:`experiment_claim` leaves to the Python side (V09, V10, V18,
        V20 ...): the procedure calls this, does its own half, then :meth:`finish_observer`.
        """
        if not self.client.holds(Channel.COMMANDS):
            raise self._missing(DriverCapability.COMMANDS)
        if experiment not in self._experiments:
            raise self._missing(DriverCapability.EXPERIMENTS)
        run_id, result_path, dropped = await self._launch(experiment, params or {}, operator)
        self._observers[run_id] = (experiment, result_path, dropped)
        return run_id

    async def finish_observer(self, run_id: str, *, mark_done: bool = True) -> ScenarioRun:
        """End an observer run (``validate.mark done`` unless it finishes on its own) and return its record."""
        if run_id not in self._observers:
            raise KeyError(f"{run_id} is not an observer run started by this driver")
        experiment, result_path, dropped = self._observers.pop(run_id)
        if mark_done:
            await self._oracle("validate.mark", {"key": "done", "value": None})
        return await self._collect(experiment, run_id, result_path, dropped)

    async def _launch(self, experiment: str, params: Mapping[str, Any], operator: str | None) -> tuple[str, str | None, tuple[str, ...]]:
        sent, dropped = self.experiment_params(experiment, params)
        args: dict[str, Any] = {"experiment": experiment, "params": sent, "wait": False}
        if operator is not None:
            if operator not in OPERATORS:
                raise ValueError(f"operator must be one of {sorted(OPERATORS)}, got {operator!r}")
            args["operator"] = operator
        if self._player is not None:
            args["player"] = self._player
        await self._subscribe_validate()
        head = await self._oracle("validate.run", args)
        if not isinstance(head, Mapping) or not isinstance(head.get("run_id"), str):
            raise ReplyParseError("validate.run run_id", json.dumps(head))
        result_path = head.get("result_path") if isinstance(head.get("result_path"), str) else None
        return head["run_id"], result_path, dropped

    async def _collect(self, experiment: str, run_id: str, result_path: str | None, dropped: tuple[str, ...]) -> ScenarioRun:
        msg = await self._await_finished(run_id, result_path)
        doc = msg.get("result")
        path = msg.get("result_path") if isinstance(msg.get("result_path"), str) else result_path
        if not isinstance(doc, Mapping) or doc.get("schema") != PRACTICE_RESULT_SCHEMA:
            raise ReplyParseError("validate_finished result", json.dumps(msg)[:2000])
        if doc.get("run_id") != run_id:
            raise ReplyParseError(f"validate_finished for {run_id}", json.dumps(doc.get("run_id")))
        run = ScenarioRun.from_practice_result(doc, path=path)
        if dropped:
            note = f"params not declared by the mod's {experiment} experiment were not sent: {', '.join(dropped)}"
            run = run.model_copy(update={"notes": f"{run.notes} | {note}" if run.notes else note})
        if self._publish is not None:
            self._publish(
                PracticeExperimentFinished(
                    practice_run_id=run_id,
                    experiment=run.experiment,
                    validation_id=run.validation_id,
                    verdict=run.driver_verdict,
                    result_path=path,
                    samples=len(run.samples),
                )
            )
        return run

    async def _await_finished(self, run_id: str, result_path: str | None) -> Mapping[str, Any]:
        """The ``validate_finished`` push of ``run_id``; reconnects and recovers the result after a lost session.

        A lost session (disconnect, malformed frame, ``busy``, the game not answering) is
        retried ``reconnect_attempts`` times; a refusal (token, ``ruleset_run`` sentinel ...)
        is configuration and raises ``NotConfigured`` at once; any other oracle failure is a
        :class:`PracticeDriverError`.
        """

        def match(m: Mapping[str, Any]) -> bool:
            return m.get("kind") == "validate_finished" and m.get("run_id") == run_id

        deadline = self._monotonic() + self.experiment_timeout_s
        attempts = 0
        while True:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                await self.abort(f"no result within {self.experiment_timeout_s:g} s")
                raise PracticeDriverError(f"experiment {run_id} did not finish within {self.experiment_timeout_s:g} s (aborted)", code="timeout")
            lost: PracticeOracleError | PracticeNotEnabled
            try:
                return await self.client.wait_push(PushChannel.VALIDATE.value, match, timeout_s=remaining)
            except PracticeTimeout:
                continue
            except PracticeNotEnabled as exc:
                if exc.code != "not_running":
                    raise  # a refusal (token, sentinel ...) is configuration, not a hiccup
                lost = exc
            except PracticeOracleError as exc:
                if not (isinstance(exc, (PracticeDisconnected, PracticeProtocolError)) or exc.code in SESSION_LOSS_CODES):
                    raise PracticeDriverError(f"waiting for {run_id} failed: {exc}", code=exc.code) from exc
                lost = exc
            attempts += 1
            if attempts > self.reconnect_attempts:
                raise PracticeDriverError(f"lost the practice session while {run_id} ran: {lost}", code=lost.code)
            await self._sleep(min(1.0 * attempts, 5.0))
            try:
                await self.client.connect()
            except PracticeNotEnabled as again:
                if again.code != "not_running":
                    raise
                continue
            except PracticeOracleError:
                continue
            recovered = await self._recover(run_id, result_path)
            if recovered is not None:
                return recovered

    def _result_file(self, raw: str) -> Path:
        p = Path(raw)
        game_dir = self.client.config.game_dir
        if not p.is_absolute() and game_dir is not None:
            p = Path(game_dir) / p
        return p

    async def _recover(self, run_id: str, result_path: str | None) -> Mapping[str, Any] | None:
        """After a reconnect: the finished result from ``validate.results`` and its file.

        ``None`` while ``run_id`` is still running (its ``validate_finished`` push will come on
        the new session). When the run finished but its result cannot be read, the push went to
        the dead session and never comes again, so this raises at once instead of waiting.
        """
        try:
            rows = await self.client.request("validate.results")
        except PracticeOracleError:
            return None
        for row in rows or []:
            if not isinstance(row, Mapping) or row.get("run_id") != run_id:
                continue
            verdict = row.get("verdict")
            raw = row.get("path") if isinstance(row.get("path"), str) else result_path
            if raw is None:
                raise PracticeDriverError(f"{run_id} finished ({verdict}) but the mod reported no result path", code="result_unreadable")
            p = self._result_file(raw)
            if not p.is_file():  # the file lives on another machine / was removed: do not guess
                raise PracticeDriverError(f"{run_id} finished ({verdict}) but its result {p} is not readable here", code="result_unreadable")
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise PracticeDriverError(f"{run_id} finished ({verdict}) but its result {p} is unreadable: {exc}", code="result_unreadable") from exc
            if not self.client.holds(Channel.SEED):
                doc, redacted = redact_seed(doc)
                self.client.stats.redacted_seeds += redacted
            return {"kind": "validate_finished", "run_id": run_id, "result_path": str(p), "result": doc}
        return None
