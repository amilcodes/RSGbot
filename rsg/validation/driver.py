"""The validation driver interface: how a scenario reaches a 1.16.1 world.

Two implementations are planned:

* :class:`~rsg.validation.rcon_driver.RconBridgeDriver` (this module's owner, M20): a local
  dedicated 1.16.1 server driven by RCON commands, with the M08 Mineflayer bridge (or any
  other :class:`~rsg.core.body.Body`) as the subject player. Python runs each scenario's
  procedure step by step.
* the rsg-practice mod driver (implemented by ``practice_client``): an integrated
  single-player world with the Fabric practice mod; the whole experiment runs in-game through
  the oracle's ``validate.run`` op and comes back as a ``rsg-practice/validation-result@1``
  document (:meth:`ValidationDriver.run_experiment` returns it as a
  :class:`~rsg.validation.results.ScenarioRun`). It also provides the capabilities RCON
  cannot: an integrated world (menu pauses freeze it, the F3 spawn-cap line exists) for V09,
  V10 and V20.

Every driver must also say which game version its world runs (:meth:`ValidationDriver.game_version`)
from a verified source; a run is stamped with it and only 1.16.1 runs decide facts.

A scenario declares the :class:`DriverCapability` set its own procedure needs. When the
driver supports the scenario's experiment, the experiment path is used instead. When neither
works, :class:`~rsg.validation.errors.DriverCapabilityMissing` (a ``NotConfigured``) says which
driver to enable; nothing is ever simulated in place of the world.
"""

from __future__ import annotations

import abc
from enum import StrEnum
from typing import Any, ClassVar, Literal, Mapping

from pydantic import BaseModel, ConfigDict

from rsg.core.assets import GameDataSource
from rsg.core.availability import HealthReport
from rsg.core.body import KeyState, PrimitiveResult
from rsg.core.clock import PauseController, PauseVariant
from rsg.core.observation import Frame, Observation
from rsg.core.units import Dimension

from .commands import CommandReply
from .errors import DriverCapabilityMissing, GameVersionUnverified
from .results import ScenarioRun, WorldInfo


class DriverCapability(StrEnum):
    COMMANDS = "commands"  # run server commands (setup and queries)
    PLAYER_STATE = "player_state"  # read the subject player's health, position, spawn point
    BODY_ACTIONS = "body_actions"  # act as the subject player (look, use, attack, select)
    GROUND_TRUTH = "ground_truth"  # structure positions, eye target, dragon state
    WORLD_ROTATION = "world_rotation"  # fresh worlds with chosen or random seeds
    INTEGRATED_WORLD = "integrated_world"  # single-player world: menus freeze it, F3 spawn-cap line exists
    CLIENT_OVERLAY = "client_overlay"  # perception of the subject's real client (F3, pie chart)
    FRAMES = "frames"  # capture rendered frames of the real client
    PAUSE = "pause"  # pause / resume the subject client (Esc, F3+Esc)
    EXPERIMENTS = "experiments"  # whole experiments run in-game (rsg-practice validate.run)
    GAME_DATA = "game_data"  # 1.16.1 data pack (loot tables) from the user's own jar
    OPERATOR = "operator"  # a human operator can act and mark semi-automatic runs


CAPABILITY_HINTS: dict[DriverCapability, str] = {
    DriverCapability.COMMANDS: "start the local 1.16.1 server with enable-rcon=true and export the RCON password (bridge.rcon_password_env)",
    DriverCapability.PLAYER_STATE: "a driver with server commands (RCON) or the rsg-practice oracle",
    DriverCapability.BODY_ACTIONS: "connect a subject body: the M08 Mineflayer bridge (bridge.bridge_dir) or a PixelBody on a real client",
    DriverCapability.GROUND_TRUTH: "server commands (locate) or the rsg-practice oracle (state.structures, state.eye_target)",
    DriverCapability.WORLD_ROTATION: "set bridge.server_jar_path and bridge.server_dir so the harness can restart the server on new seeds",
    DriverCapability.INTEGRATED_WORLD: "use the rsg-practice mod driver on a single-player world (RCON only reaches dedicated servers)",
    DriverCapability.CLIENT_OVERLAY: "a real 1.16.1 client with pixel perception (rsg.perception overlay readers) attached to the driver",
    DriverCapability.FRAMES: "a frame source on the real client (rsg.shell capture, macOS Screen Recording permission)",
    DriverCapability.PAUSE: "a subject body that can pause (PixelBody on a real client, or the state body with Carpet freeze)",
    DriverCapability.EXPERIMENTS: "the rsg-practice mod driver (validate.run)",
    DriverCapability.GAME_DATA: "set paths.client_jar_path to your own 1.16.1 client jar",
    DriverCapability.OPERATOR: "run semi-automatic scenarios with an operator at the client (validate.mark)",
}


class PlayerProbe(BaseModel):
    """Ground truth about the subject player (privileged; VALIDATION only)."""

    model_config = ConfigDict(frozen=True)

    name: str
    health: float | None = None
    max_health: float | None = None
    absorption: float | None = None
    food: int | None = None
    pos: tuple[float, float, float] | None = None
    dimension: Dimension | None = None
    spawn: tuple[int, int, int] | None = None
    spawn_dimension: Dimension | None = None
    sleeping: bool | None = None


BodyActionKind = Literal["look", "use", "attack", "select_slot", "swap_offhand", "release_all", "move", "drop", "wait"]


class BodyAction(BaseModel):
    """One action of the subject player, dispatched to the driver's body."""

    model_config = ConfigDict(frozen=True)

    kind: BodyActionKind
    yaw: float | None = None
    pitch: float | None = None
    hold_ticks: int = 1
    slot: int | None = None
    keys: KeyState | None = None
    ticks: int | None = None
    stack: bool = False


class ValidationDriver(abc.ABC):
    """How a scenario reaches the world. Unsupported operations raise ``DriverCapabilityMissing``."""

    name: ClassVar[str] = "abstract"

    # -- capabilities ----------------------------------------------------------------------------------------
    @abc.abstractmethod
    def capabilities(self) -> frozenset[DriverCapability]: ...

    def has(self, *caps: DriverCapability) -> bool:
        have = self.capabilities()
        return all(c in have for c in caps)

    def missing(self, caps: frozenset[DriverCapability] | set[DriverCapability]) -> list[DriverCapability]:
        have = self.capabilities()
        return sorted((c for c in caps if c not in have), key=lambda c: c.value)

    def require(self, scenario: str, *caps: DriverCapability) -> None:
        for c in caps:
            if c not in self.capabilities():
                raise DriverCapabilityMissing(scenario, c.value, self.name, CAPABILITY_HINTS[c])

    def _missing(self, cap: DriverCapability) -> DriverCapabilityMissing:
        return DriverCapabilityMissing("driver", cap.value, self.name, CAPABILITY_HINTS[cap])

    def availability(self) -> HealthReport:  # pragma: no cover - overridden
        raise NotImplementedError

    # -- lifecycle --------------------------------------------------------------------------------------------
    async def start(self) -> WorldInfo:
        return WorldInfo()

    async def stop(self) -> None:
        return None

    @property
    def player(self) -> str:
        """Name of the subject player (the bot or the operator's client)."""
        raise self._missing(DriverCapability.PLAYER_STATE)

    # -- world -----------------------------------------------------------------------------------------------
    async def command(self, command: str) -> CommandReply:
        raise self._missing(DriverCapability.COMMANDS)

    async def wait_ticks(self, ticks: int) -> None:
        raise self._missing(DriverCapability.COMMANDS)

    async def game_time(self) -> int:
        raise self._missing(DriverCapability.COMMANDS)

    async def world_info(self) -> WorldInfo:
        return WorldInfo()

    async def game_version(self) -> tuple[str, str]:
        """``(version, source)`` of the world this driver reaches, from a verified source.

        Raises :class:`~rsg.validation.errors.GameVersionUnverified` (a ``NotConfigured``) when
        the version cannot be verified; drivers never assume 1.16.1.
        """
        raise GameVersionUnverified(self.name, "this driver has no verified version source")

    async def new_world(self, seed: int | None = None) -> WorldInfo:
        raise self._missing(DriverCapability.WORLD_ROTATION)

    # -- subject ----------------------------------------------------------------------------------------------
    async def probe_player(self) -> PlayerProbe:
        raise self._missing(DriverCapability.PLAYER_STATE)

    async def act(self, action: BodyAction) -> PrimitiveResult:
        raise self._missing(DriverCapability.BODY_ACTIONS)

    async def observe(self) -> Observation:
        raise self._missing(DriverCapability.CLIENT_OVERLAY)

    async def grab_frame(self) -> Frame:
        raise self._missing(DriverCapability.FRAMES)

    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        """Low-level pause of the subject client. Scenarios use :meth:`pause_controller` instead."""
        raise self._missing(DriverCapability.PAUSE)

    async def resume(self) -> PrimitiveResult:
        """Low-level resume of the subject client. Scenarios use :meth:`pause_controller` instead."""
        raise self._missing(DriverCapability.PAUSE)

    def pause_controller(self, variant: PauseVariant) -> PauseController:
        """A :class:`~rsg.core.clock.PauseController` over the subject body and its clock.

        The core contract makes the PauseController the only component that pauses or resumes;
        it confirms every pause from the frame (``confirm_paused``) and keeps the body's
        :class:`~rsg.core.clock.GameClock` in step. V20 measures the variant it is given, so the
        controller is built with that variant marked as allowed (``pause_frame_validated``):
        validating the F3+Esc frame is exactly what V20 is for.
        """
        raise self._missing(DriverCapability.PAUSE)

    # -- data and experiments -------------------------------------------------------------------------------
    def game_data(self) -> GameDataSource:
        raise self._missing(DriverCapability.GAME_DATA)

    def supports_experiment(self, experiment: str) -> bool:
        return False

    async def run_experiment(self, experiment: str, params: Mapping[str, Any], *, operator: str | None = None) -> ScenarioRun:
        raise self._missing(DriverCapability.EXPERIMENTS)


class OfflineDriver(ValidationDriver):
    """No world at all: only offline scenarios (V21 from the jar's data pack) can run.

    ``game_data`` is whatever :class:`~rsg.core.assets.GameDataSource` the caller passes
    (``JarAssetSource`` over the user's 1.16.1 jar); without one, GAME_DATA is missing too.
    """

    name: ClassVar[str] = "offline"

    def __init__(self, data: GameDataSource | None = None, *, game_version: str | None = None, version_source: str | None = None) -> None:
        """``game_version`` must come from a verified source (``JarAssetSource`` verifies its jar's
        ``version.json`` on construction and is recognised without it)."""
        self._data = data
        self._version = game_version
        self._version_source = version_source

    def capabilities(self) -> frozenset[DriverCapability]:
        return frozenset({DriverCapability.GAME_DATA}) if self._data is not None else frozenset()

    def availability(self) -> HealthReport:
        from rsg.core.availability import Availability

        if self._data is None:
            return HealthReport(component="validation.offline", availability=Availability.NOT_CONFIGURED, enable_hint=CAPABILITY_HINTS[DriverCapability.GAME_DATA])
        return HealthReport(component="validation.offline", availability=Availability.AVAILABLE)

    def game_data(self) -> GameDataSource:
        if self._data is None:
            raise self._missing(DriverCapability.GAME_DATA)
        return self._data

    async def game_version(self) -> tuple[str, str]:
        if self._version is not None:
            return self._version, self._version_source or "declared by the caller"
        from rsg.core.assets import JarAssetSource
        from rsg.core.version import GAME_VERSION

        if isinstance(self._data, JarAssetSource):  # its constructor refused any jar but 1.16.1
            return GAME_VERSION, f"client jar version.json ({self._data.jar_path.name})"
        raise GameVersionUnverified(self.name, "pass a JarAssetSource over your 1.16.1 client jar (or a verified game_version)")
