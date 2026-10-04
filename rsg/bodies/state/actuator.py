"""StateActuator: the core ``Actuator`` protocol over the Mineflayer bridge.

Semantics are the keyboard-and-mouse ones of the pixel body, so skills run unchanged:

* ``look`` converts F3 degrees to Mineflayer radians at this boundary (``facing_to_mineflayer``)
  and the bridge slews the camera (no snaps); relative looks are clockwise / down-positive.
* ``aim_at_screen`` inverts the client's camera model (frame pixel -> look direction), so detector
  pixels from a mirror client can be aimed at, as on the pixel body.
* ``attack`` / ``use`` hold the mouse buttons on whatever the crosshair targets; ``set_keys`` holds
  the movement keys AND the mouse buttons until the next ``set_keys`` (a held attack keeps breaking
  blocks, a held use keeps eating or repeats at the item-use cooldown), as on the pixel body.
* ``gui_click`` and ``click_widget`` plan a human-like cursor path to the slot or widget; the bridge
  clicks when the path ends, and the path is handed to observers (the teacher recorder).
* ``pause`` / ``resume`` freeze the server's ticking (pause-tier rehearsal; Carpet, untested live),
  and ``query_paused`` reports the exact frozen state.

Failures the bridge reports (refusals and handler errors alike) become ``PrimitiveResult.failure``
with a registered reason code; missing dependencies raise ``NotConfigured``; ruleset denials raise
``InputDenied``; protocol misuse raises ``ContractViolation``.

``start()`` connects and returns only once the bridge has reported a world tick, so a clock started
right after ``body.start()`` anchors on the exact world age.
"""

import asyncio
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal

from rsg.core.body import KeyState, LookMode, MouseButton, PrimitiveResult
from rsg.core.clock import PauseVariant
from rsg.core.errors import Unavailable
from rsg.core.input_policy import Chord
from rsg.core.observation import ScreenType
from rsg.core.outcome import register_reason_codes
from rsg.core.units import Facing, facing_from_mineflayer, facing_to_mineflayer
from rsg.core.version import TICKS_PER_SECOND

from . import convert
from .client import BridgeActionFailed, BridgeError, StateBridgeClient
from .cursor import SLOT_PX, CursorPoint, CursorState, GuiGeometry
from .projection import pixel_to_facing
from .protocol import WireSnapshot

log = logging.getLogger(__name__)

register_reason_codes(
    "state",
    {
        "action_failed": "the Mineflayer bridge could not perform the action",
        "look_unsettled": "the camera did not settle on the target within the look budget",
        "no_view": "no snapshot with a camera is available to aim from",
    },
)


@dataclass(frozen=True)
class ActionRecord:
    """One actuator call, as handed to observers (teacher recorder).

    Observers see every call twice: ``phase="start"`` before it is sent (``result`` None, so
    held keys and cursor paths are known while the action runs) and ``phase="end"`` with the result.
    """

    name: str
    args: dict[str, Any]
    phase: Literal["start", "end"]
    result: PrimitiveResult | None
    tick: int | None
    cursor_path: tuple[CursorPoint, ...] = ()
    keys: KeyState | None = None


ActionObserver = Callable[[ActionRecord], None]


def _bridge_failure(exc: BridgeError) -> PrimitiveResult:
    """A bridge-reported failure as a primitive result (never an escaping exception)."""
    return PrimitiveResult.failure(
        "state.action_failed",
        detail={"code": exc.code, "message": str(exc), "unexpected": not isinstance(exc, BridgeActionFailed)},
    )


def _controls(keys: KeyState) -> dict[str, bool]:
    return {
        "forward": keys.forward,
        "back": keys.back,
        "left": keys.left,
        "right": keys.right,
        "jump": keys.jump,
        "sneak": keys.sneak,
        "sprint": keys.sprint,
    }


@dataclass
class StateActuator:
    client: StateBridgeClient
    geometry: GuiGeometry | None = None
    observers: list[ActionObserver] = field(default_factory=list)
    request_timeout_s: float = 30.0
    post_connect: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    spawn_timeout_s: float = 60.0
    spawn_poll_s: float = 0.25

    def __post_init__(self) -> None:
        self.cursor = CursorState(self.geometry) if self.geometry is not None else None
        self._held = KeyState()

    # -- lifecycle -----------------------------------------------------------------------------------
    async def start(self) -> None:
        """Connect, wait for the first world tick, then run the post-connect hooks (mirror attach)."""
        if self.client.connected:
            return
        await self.client.connect()
        try:
            await self._await_first_tick()
            for hook in self.post_connect:
                await hook()
        except BaseException:
            await self.client.close()
            raise

    async def _await_first_tick(self) -> WireSnapshot:
        """The first snapshot carrying the server's world age (the bot has spawned).

        The bridge streams from the tick after ``subscribe``; a snapshot is pulled at once so a
        spawned bot never costs a poll interval. Raises ``Unavailable`` after ``spawn_timeout_s``.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.spawn_timeout_s
        snap = self.client.latest or await self.client.pull_snapshot()
        while snap.server_tick is None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise Unavailable("the bridge reported no world tick in time (has the bot spawned?)")
            snap = await self.client.wait_snapshot(after_seq=snap.seq, timeout_s=min(self.spawn_poll_s, remaining))
        return snap

    async def stop(self) -> None:
        await self.client.close()

    # -- helpers ---------------------------------------------------------------------------------------
    def _tick(self) -> int | None:
        snap = self.client.latest
        return None if snap is None else snap.tick

    def _notify(self, record: ActionRecord) -> None:
        for obs in list(self.observers):
            try:
                obs(record)
            except Exception:
                log.exception("actuator observer failed")

    def _timeout(self, ticks: int = 0) -> float:
        return self.request_timeout_s + 2.0 * ticks / TICKS_PER_SECOND

    async def _act(
        self,
        name: str,
        args: dict[str, Any],
        call: Callable[[], Awaitable[Any]],
        *,
        ticks_key: str | None = "ticks",
        cursor_path: tuple[CursorPoint, ...] = (),
        keys: KeyState | None = None,
    ) -> PrimitiveResult:
        self._notify(ActionRecord(name, args, "start", None, self._tick(), cursor_path, keys))
        try:
            raw = await call()
        except BridgeError as exc:  # ACTION_FAILED / BUSY and any handler error the bridge reports
            result = _bridge_failure(exc)
        except Unavailable as exc:
            result = PrimitiveResult.failure("core.unavailable", detail={"message": str(exc)})
        else:
            detail = dict(raw) if isinstance(raw, dict) else {}
            ticks = detail.pop(ticks_key, None) if ticks_key else None
            result = PrimitiveResult.success(ticks_elapsed=ticks if isinstance(ticks, int) else None, detail=detail)
        self._notify(ActionRecord(name, args, "end", result, self._tick(), cursor_path, keys))
        return result

    # -- camera ------------------------------------------------------------------------------------------
    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult:
        if mode is LookMode.ABS:
            yaw_mf, pitch_mf = facing_to_mineflayer(Facing(yaw_deg, pitch_deg))
            params = {"yaw": yaw_mf, "pitch": pitch_mf, "mode": "abs"}
        else:
            # F3: yaw clockwise-positive, pitch down-positive; Mineflayer: both the other way round.
            params = {"yaw": -math.radians(yaw_deg), "pitch": -math.radians(pitch_deg), "mode": "rel"}
        args = {"yaw_deg": yaw_deg, "pitch_deg": pitch_deg, "mode": mode.value}
        self._notify(ActionRecord("look", args, "start", None, self._tick()))
        try:
            raw = await self.client.call("look", timeout_s=self._timeout(200), **params)
        except BridgeError as exc:
            result = _bridge_failure(exc)
        except Unavailable as exc:
            result = PrimitiveResult.failure("core.unavailable", detail={"message": str(exc)})
        else:
            final = facing_from_mineflayer(raw["yaw"], raw["pitch"]) if "yaw" in raw and "pitch" in raw else None
            detail = {"settled": bool(raw.get("settled")), "superseded": bool(raw.get("superseded", False))}
            if final is not None:
                detail.update(yaw_deg=final.yaw, pitch_deg=final.pitch)
            if raw.get("settled"):
                result = PrimitiveResult.success(ticks_elapsed=raw.get("ticks"), detail=detail)
            else:
                result = PrimitiveResult.failure("state.look_unsettled", ticks_elapsed=raw.get("ticks"), detail=detail)
        self._notify(ActionRecord("look", args, "end", result, self._tick()))
        return result

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult:
        snap = self.client.latest
        if snap is None or snap.player is None:
            result = PrimitiveResult.failure("state.no_view")
            self._notify(ActionRecord("aim_at_screen", {"px": px, "py": py}, "end", result, self._tick()))
            return result
        target = pixel_to_facing(convert.camera_of(snap), convert.player_facing(snap), px, py)
        return await self.look(target.yaw, target.pitch, LookMode.ABS)

    # -- keys and buttons -----------------------------------------------------------------------------------
    async def set_keys(self, keys: KeyState) -> PrimitiveResult:
        """Hold exactly ``keys`` (movement keys and mouse buttons) until the next call."""
        result = await self._act(
            "set_keys",
            {},
            lambda: self.client.call("set_controls", controls=_controls(keys), buttons={"attack": keys.attack, "use": keys.use}),
            keys=keys,
        )
        if result.ok:
            self._held = keys
        return result

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        calls: list[Awaitable[Any]] = [self.client.call("move", timeout_s=self._timeout(ticks), controls=_controls(keys), ticks=ticks)]
        if keys.attack:
            calls.append(self.client.call("attack", timeout_s=self._timeout(ticks), hold_ticks=ticks))
        if keys.use:
            calls.append(self.client.call("use", timeout_s=self._timeout(ticks), hold_ticks=ticks))

        async def run() -> Any:
            results = await asyncio.gather(*calls)
            return results[0]

        return await self._act("move", {"ticks": ticks}, run, keys=keys)

    async def attack(self, hold_ticks: int) -> PrimitiveResult:
        return await self._act(
            "attack", {"hold_ticks": hold_ticks}, lambda: self.client.call("attack", timeout_s=self._timeout(hold_ticks), hold_ticks=hold_ticks)
        )

    async def use(self, hold_ticks: int) -> PrimitiveResult:
        return await self._act(
            "use", {"hold_ticks": hold_ticks}, lambda: self.client.call("use", timeout_s=self._timeout(hold_ticks), hold_ticks=hold_ticks)
        )

    async def select_slot(self, slot: int) -> PrimitiveResult:
        return await self._act("select_slot", {"slot": slot}, lambda: self.client.call("select_slot", slot=slot))

    async def drop(self, stack: bool) -> PrimitiveResult:
        return await self._act("drop", {"stack": stack}, lambda: self.client.call("drop", stack=stack))

    async def swap_offhand(self) -> PrimitiveResult:
        return await self._act("swap_offhand", {}, lambda: self.client.call("swap_offhand"))

    # -- screens ---------------------------------------------------------------------------------------------
    def _screen(self) -> tuple[ScreenType | None, bool]:
        snap = self.client.latest
        if snap is None or snap.screen is None:
            return None, False
        st = convert.screen_type(snap)
        if self.cursor is not None and st is not None:
            self.cursor.on_screen(st)
        return st, bool(snap.screen.recipe_book_open)

    async def open_inventory(self) -> PrimitiveResult:
        result = await self._act("open_inventory", {}, lambda: self.client.call("open_inventory"))
        if result.ok and self.cursor is not None:
            self.cursor.on_screen(ScreenType.INVENTORY)
        return result

    async def close_screen(self) -> PrimitiveResult:
        result = await self._act("close_screen", {}, lambda: self.client.call("close_screen"))
        if result.ok and self.cursor is not None:
            self.cursor.on_screen(ScreenType.IN_GAME)
        return result

    def _plan_slot(self, slot_id: int) -> tuple[CursorPoint, ...]:
        screen, book = self._screen()
        if self.cursor is None or self.geometry is None or screen is None:
            return ()
        target = self.geometry.slot_center_px(screen, slot_id, book)
        if target is None:
            return ()
        return tuple(self.cursor.plan(target, SLOT_PX * self.geometry.gui_scale))

    async def gui_click(self, slot_id: int, button: MouseButton, shift: bool) -> PrimitiveResult:
        path = self._plan_slot(slot_id)
        path_ticks = max(0, len(path) - 1)
        return await self._act(
            "gui_click",
            {"slot": slot_id, "button": button.value, "shift": shift},
            lambda: self.client.call(
                "window_click", timeout_s=self._timeout(path_ticks), slot=slot_id, button=button.value, shift=shift, path_ticks=path_ticks
            ),
            cursor_path=path,
        )

    async def click_widget(self, widget_id: str) -> PrimitiveResult:
        path: tuple[CursorPoint, ...] = ()
        screen, book = self._screen()
        if self.cursor is not None and self.geometry is not None and screen is not None:
            rect = self.geometry.widgets(screen, book).get(widget_id)
            if rect is not None:
                path = tuple(self.cursor.plan((rect.x + rect.w / 2.0, rect.y + rect.h / 2.0), min(rect.w, rect.h)))
        return await self._act(
            "click_widget", {"widget": widget_id}, lambda: self.client.call("click_widget", widget=widget_id), cursor_path=path
        )

    async def recipe_book_craft(self, item_id: str, count: int) -> PrimitiveResult:
        """``count`` single recipe clicks (the bridge never turns a count into craft-all)."""
        return await self._act(
            "recipe_book_craft",
            {"item": item_id, "count": count},
            lambda: self.client.call("craft", timeout_s=self._timeout(count * TICKS_PER_SECOND), item=item_id, count=count),
        )

    async def press_chord(self, chord: Chord) -> PrimitiveResult:
        return await self._act("press_chord", {"chord": chord.value}, lambda: self.client.call("chord", chord=chord.value))

    # -- always legal ------------------------------------------------------------------------------------------
    async def release_all(self) -> PrimitiveResult:
        self._held = KeyState()
        if not self.client.connected:
            return PrimitiveResult.failure("core.unavailable", detail={"message": "bridge not connected"})
        return await self._act("release_all", {}, lambda: self.client.call("release_all"))

    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        return await self._act("pause", {"variant": variant.value}, lambda: self.client.call("freeze", frozen=True, variant=variant.value))

    async def resume(self) -> PrimitiveResult:
        return await self._act("resume", {}, lambda: self.client.call("freeze", frozen=False))

    async def wait_ticks(self, ticks: int) -> PrimitiveResult:
        return await self._act(
            "wait_ticks", {"ticks": ticks}, lambda: self.client.call("wait_ticks", timeout_s=self._timeout(ticks), ticks=ticks)
        )

    async def query_paused(self) -> bool | None:
        if not self.client.connected:
            return None
        try:
            status = await self.client.call("status")
        except (Unavailable, BridgeError):
            return None
        if not isinstance(status, dict):
            return None
        if status.get("freeze_lost"):
            log.warning("the bridge dropped a freeze whose world age kept advancing: the world is NOT paused")
        frozen = status.get("frozen")
        return bool(frozen) if frozen is not None else None
