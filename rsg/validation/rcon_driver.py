"""The RCON + bridge validation driver (M20's own implementation of the driver interface).

* **World:** a local dedicated 1.16.1 server reached through :class:`~rsg.validation.rcon.RconClient`
  (``COMMANDS``, ``PLAYER_STATE``, ``GROUND_TRUTH``). Time is the server's ``gametime``: waits
  poll it, so a stalled server fails loudly instead of yielding fabricated timings.
* **Subject:** any :class:`~rsg.core.body.Body` playing on that server, normally the M08
  Mineflayer bot built by :func:`build_bridge_subject` (``BODY_ACTIONS``; ``PAUSE`` when the
  body can pause). The subject's name is ``bridge.bot_username``.
* **Optional:** a :class:`~rsg.core.body.FrameSource` on a real client (``FRAMES``), a client
  perception body (``CLIENT_OVERLAY``), a :class:`~rsg.validation.server.ServerController`
  for fresh worlds (``WORLD_ROTATION``) and the user's jar data pack (``GAME_DATA``).

**Game version.** RCON cannot ask a vanilla 1.16.1 server for its version, so
:meth:`RconBridgeDriver.game_version` takes it from, in order: the controller's
``Starting minecraft server version`` log line (the process actually running), an explicitly
verified ``game_version``, or the configured server jar's ``version.json``. Without any of them
every scenario reports ``not_configured``; a non-1.16.1 server is refused the same way.

It never claims ``INTEGRATED_WORLD``: RCON exists only on dedicated servers, where a client's
menu does not pause the world and the F3 spawn-cap line is absent. V09, V10 and V20 therefore
need the rsg-practice driver (or must stay unvalidated).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, ClassVar

from rsg.core.assets import GameDataSource
from rsg.core.availability import Availability, HealthReport, untested
from rsg.core.body import Body, BodyKind, FrameSource, LookMode, PrimitiveResult
from rsg.core.clock import GameClock, PauseController, PauseVariant
from rsg.core.config import Settings
from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, ObsChannel, Observation
from rsg.core.ruleset import CapabilityToken, ProcessRole, Ruleset, RunMode, active_ruleset
from rsg.core.units import Dimension
from rsg.core.version import GAME_VERSION

from . import commands as C
from .driver import BodyAction, DriverCapability, PlayerProbe, ValidationDriver
from .errors import GameVersionUnverified, RconError, ReplyParseError
from .rcon import RconClient
from .results import WorldInfo

Sleep = Callable[[float], Awaitable[None]]


class RconBridgeDriver(ValidationDriver):
    """Dedicated server via RCON, subject player via a Body (the Mineflayer bot by default)."""

    name: ClassVar[str] = "rcon_bridge"

    def __init__(
        self,
        rcon: RconClient,
        *,
        player: str,
        body: Body | None = None,
        clock: GameClock | None = None,
        frames: FrameSource | None = None,
        overlay: Body | None = None,
        server: Any | None = None,
        data: GameDataSource | None = None,
        operator: bool = False,
        server_jar: Path | str | None = None,
        game_version: str | None = None,
        version_source: str | None = None,
        poll_interval_s: float = 0.05,
        stall_factor: float = 4.0,
        sleep: Sleep = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rcon = rcon
        self._player = player
        self.body = body
        self.clock = clock
        self.frames = frames
        self.overlay = overlay
        self.server = server
        self.data = data
        self.operator = operator
        self.server_jar = Path(server_jar) if server_jar is not None else None
        self._game_version = game_version
        self._version_source = version_source
        self._jar_version: tuple[str, str] | None = None
        self._pause_clock: GameClock | None = None
        self.poll_interval_s = poll_interval_s
        self.stall_factor = stall_factor
        self._sleep = sleep
        self._monotonic = monotonic
        self._body_started = False

    # -- capabilities -----------------------------------------------------------------------------------------
    def capabilities(self) -> frozenset[DriverCapability]:
        caps = {DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.GROUND_TRUTH}
        if self.body is not None:
            caps.add(DriverCapability.BODY_ACTIONS)
            if self.body.capabilities.can_pause:
                caps.add(DriverCapability.PAUSE)
        if self.frames is not None:
            caps.add(DriverCapability.FRAMES)
        if self.overlay is not None and ObsChannel.F3 in self.overlay.capabilities.channels and self.overlay.kind in (BodyKind.PIXEL, BodyKind.HYBRID):
            caps.add(DriverCapability.CLIENT_OVERLAY)
        if self.server is not None:
            caps.add(DriverCapability.WORLD_ROTATION)
        if self.data is not None:
            caps.add(DriverCapability.GAME_DATA)
        if self.operator:
            caps.add(DriverCapability.OPERATOR)
        return frozenset(caps)

    def availability(self) -> HealthReport:
        r = self.rcon.availability()
        if r.availability is not Availability.AVAILABLE:
            return HealthReport(component="validation.driver.rcon_bridge", availability=r.availability, detail=r.detail, enable_hint=r.enable_hint)
        return HealthReport(component="validation.driver.rcon_bridge", availability=Availability.AVAILABLE, detail=", ".join(sorted(c.value for c in self.capabilities())))

    @property
    def player(self) -> str:
        return self._player

    # -- lifecycle --------------------------------------------------------------------------------------------
    async def start(self) -> WorldInfo:
        """Connect RCON, start the subject body (then its clock); idempotent."""
        await self.rcon.connect()
        if self.body is not None and not self._body_started:
            await self.body.start()
            self._body_started = True
            if self.clock is not None and not self.clock.started:
                self.clock.start()
        return await self.world_info()

    async def stop(self) -> None:
        try:
            if self.body is not None and self._body_started:
                await self.body.stop()
        finally:
            self._body_started = False
            await self.rcon.close()

    # -- world ------------------------------------------------------------------------------------------------
    async def command(self, command: str) -> C.CommandReply:
        return await self.rcon.command(command)

    async def game_time(self) -> int:
        return C.parse_time((await self.command(C.time_query("gametime"))).text)

    async def wait_ticks(self, ticks: int) -> None:
        """Wait until the server's game time advanced ``ticks``; raises if the server stalls."""
        if ticks <= 0:
            return
        start = await self.game_time()
        target = start + ticks
        deadline = self._monotonic() + max(2.0, ticks / 20.0 * self.stall_factor)
        while True:
            await self._sleep(min(self.poll_interval_s, max(0.0, (target - start) / 20.0)))
            now = await self.game_time()
            if now >= target:
                return
            if self._monotonic() > deadline:
                raise RconError(f"server game time stalled: wanted tick {target}, still at {now}")

    async def world_info(self) -> WorldInfo:
        seed: int | None = None
        diff: str | None = None
        try:
            seed = C.parse_seed((await self.command(C.seed())).text)
        except ReplyParseError:
            seed = None
        try:
            diff = C.parse_difficulty((await self.command(C.difficulty())).text)
        except ReplyParseError:
            diff = None
        level = getattr(self.server, "level_name", None)
        return WorldInfo(seed=seed, difficulty=diff, level_name=level)

    async def game_version(self) -> tuple[str, str]:
        """``(version, source)``: the server's start-up log line, a verified declaration, or the jar."""
        found: tuple[str, str] | None = None
        logged = getattr(self.server, "version", None)
        if isinstance(logged, str) and logged:
            found = (logged, "server start-up log line")
        elif self._game_version is not None:
            found = (self._game_version, self._version_source or "declared by the caller")
        elif self.server_jar is not None:
            if self._jar_version is None:
                from .server import server_jar_version

                jv = server_jar_version(self.server_jar)
                self._jar_version = (jv.version, jv.source)
            found = self._jar_version
        if found is None:
            raise GameVersionUnverified(self.name, "set bridge.server_jar_path to the jar the local server runs (its version.json is checked)")
        if found[0] != GAME_VERSION:
            raise GameVersionUnverified(self.name, f"the server runs Minecraft {found[0]} ({found[1]}), not {GAME_VERSION}")
        return found

    async def new_world(self, seed: int | None = None) -> WorldInfo:
        if self.server is None:
            raise self._missing(DriverCapability.WORLD_ROTATION)
        if self.body is not None and self._body_started:
            await self.body.stop()
            self._body_started = False
        await self.rcon.close()
        await self.server.rotate(seed)
        return await self.start()

    # -- subject ------------------------------------------------------------------------------------------------
    async def _num(self, path: str) -> float | None:
        reply = (await self.command(C.data_get_entity(self._player, path))).text
        if "Found no elements matching" in reply or "No entity was found" in reply:
            return None
        return C.parse_entity_number(reply)

    async def probe_player(self) -> PlayerProbe:
        reply = (await self.command(C.data_get_entity(self._player, "Health"))).text
        if "No entity was found" in reply:
            return PlayerProbe(name=self._player)  # offline / dead: everything unknown
        health = C.parse_entity_number(reply)
        try:
            max_health: float | None = C.parse_attribute_value((await self.command(C.attribute_get(self._player, "generic.max_health"))).text)
        except ReplyParseError:
            max_health = None
        food = await self._num("foodLevel")
        absorption = await self._num("AbsorptionAmount")
        pos = C.parse_entity_vec3((await self.command(C.data_get_entity(self._player, "Pos"))).text)
        dim_text = (await self.command(C.data_get_entity(self._player, "Dimension"))).text
        try:
            dimension: Dimension | None = Dimension(C.parse_entity_string(dim_text))
        except (ReplyParseError, ValueError):
            dimension = None
        sx, sy, sz = (await self._num("SpawnX"), await self._num("SpawnY"), await self._num("SpawnZ"))
        spawn = None if sx is None or sy is None or sz is None else (int(sx), int(sy), int(sz))
        spawn_dim: Dimension | None = None
        if spawn is not None:
            sd = (await self.command(C.data_get_entity(self._player, "SpawnDimension"))).text
            try:
                spawn_dim = Dimension(C.parse_entity_string(sd))
            except (ReplyParseError, ValueError):
                spawn_dim = None
        sleeping = await self._num("SleepTimer")
        return PlayerProbe(
            name=self._player,
            health=health,
            max_health=max_health,
            absorption=absorption,
            food=None if food is None else int(food),
            pos=pos,
            dimension=dimension,
            spawn=spawn,
            spawn_dimension=spawn_dim,
            sleeping=None if sleeping is None else sleeping > 0,
        )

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
        if DriverCapability.PAUSE not in self.capabilities():
            raise self._missing(DriverCapability.PAUSE)
        assert self.body is not None
        clock = self.clock
        if clock is None:  # a body without a shared clock: the controller still tracks the pause state
            if self._pause_clock is None:
                self._pause_clock = GameClock()
            clock = self._pause_clock
        ruleset = active_ruleset() or Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
        if not ruleset.pauses_allowed:
            from rsg.core.errors import RulesetViolation

            raise RulesetViolation(f"the active ruleset ({ruleset.mode.value}, {ruleset.timing_tier.value} tier) does not allow pauses")
        return PauseController(ruleset, clock, self.body, preferred_variant=variant, pause_frame_validated=True)

    def game_data(self) -> GameDataSource:
        if self.data is None:
            raise self._missing(DriverCapability.GAME_DATA)
        return self.data


@untested("needs node + npm install in bridge/mineflayer and a live offline-mode 1.16.1 server")
def build_bridge_subject(
    settings: Settings,
    ruleset: Ruleset,
    bus: EventBus,
    *tokens: CapabilityToken,
    facts: FactBase | None = None,
    transport: Any | None = None,
) -> tuple[Body, GameClock]:
    """The M08 Mineflayer bot as the validation subject (teacher variant: full state allowed).

    Tokens: ``MINEFLAYER_STATE_LOS``, ``INPUT_PROTOCOL`` and ``MINEFLAYER_STATE_FULL`` (all
    granted to the VALIDATION validator). ``transport`` defaults to the WebSocket of a running
    bridge (``BridgeProcess``); the driver starts the body and then the clock.
    """
    from rsg.bodies.state import BridgeTickSource, build_state_body  # lazy: privileged body

    ticks = BridgeTickSource()
    clock = GameClock(tick_source=ticks)
    body = build_state_body(settings, ruleset, clock, bus, *tokens, transport=transport, teacher=True, facts=facts, tick_source=ticks)
    return body, clock
