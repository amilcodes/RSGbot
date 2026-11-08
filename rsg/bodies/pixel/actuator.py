"""PixelActuator: the Body actuator over OS keyboard / mouse input into the real client.

Every primitive is one (or a few) :class:`~rsg.shell.input.InputController` batches, so the
focus check, the denylist, the max-hold watchdog, release-on-exception and the kill switch
apply to all of them. Failures that are about the situation (focus lost, a widget that is not
on screen, an unreadable facing) come back as ``PrimitiveResult.failure`` with a registered
``pixel.*`` reason; ruleset violations (``InputDenied``) and missing calibration
(``NotConfigured``) are raised.

Semantics (identical to the other bodies where the game allows):

* ``look`` ABS reads the F3 facing (a fresh frame when the cached one is stale), turns the
  shortest way, re-reads and corrects up to ``look_max_corrections`` times; REL sends the
  counts for the given degrees. ``aim_at_screen`` turns so the frame pixel lands under the
  crosshair (perspective from the FOV in force, the frame size and a facing read AFTER the
  last turn; a level camera is assumed, and said, otherwise). It refuses while the sprint key
  or the use button is held (``pixel.fov_dynamic``): sprinting and drawing a bow scale the
  rendered FOV. The camera only turns in game: with a screen open the mouse moves the cursor
  instead, so both refuse. Every relative move marks earlier facings invalid
  (:meth:`~rsg.bodies.pixel.view.PixelView.mark_turned`).
* ``set_keys`` holds exactly the given movement keys and mouse buttons until the next call
  (re-asserting refreshes the max-hold timer); ``move`` holds them for ``ticks`` game ticks
  of wall time (20 TPS) and releases them.
* ``gui_click`` / ``click_widget`` move the real cursor to the centre of the widget rectangle
  from the latest ScreenState (``slot.<id>`` for slots) and click, after re-verifying the
  window's position with the window server (a moved window is adopted, a target outside it
  is refused); ``recipe_book_craft`` clicks ``recipe_book.recipe.<item>`` ``count`` times
  (single clicks, never craft-all). ``click_widget`` never clicks a widget that leaves a
  pause screen (``pause_menu.back_to_game``): only the PauseController resumes.
* ``open_inventory`` and ``close_screen`` re-read the screen and fail unless it changed as
  expected. ``close_screen`` uses the inventory key for container screens (it closes them
  in 1.16.1), and Escape only for the chat screen. ``pause`` / ``resume`` press Escape (or
  F3+Escape) through :class:`~rsg.shell.pause.PauseKeys`; ``pause`` presses on any screen
  where Escape cannot hurt (also an unread one: the PauseController's pixel confirmation
  judges the result) and refuses only the title, loading, death and credits screens.
* ``press_chord`` needs the in-game view: with a screen open the client ignores F3 combos
  and the pie digits would swap the hovered slot into the hotbar. Pie digits also select
  that hotbar slot in game (1.16.1 fires the hotbar binding too); the result says so.
* ``drop(stack=True)`` is refused on macOS: the client's drop-stack modifier is Command
  there, and Command+Q quits the client.
"""

from __future__ import annotations

import asyncio
import functools
import sys
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypeVar

from rsg.core.body import KeyState, LookMode, MouseButton, PrimitiveResult
from rsg.core.clock import PauseVariant
from rsg.core.errors import InputDenied, NotConfigured
from rsg.core.input_policy import PAUSE_ONLY_CHORDS, Chord, InputPolicy
from rsg.core.items import SlotState
from rsg.core.observation import Observation, ScreenState, ScreenType
from rsg.core.version import TICKS_PER_SECOND
from rsg.perception.gui.widgets import recipe_widget
from rsg.shell.errors import FocusLost, GeometryChanged, InputKilled
from rsg.shell.input import InputController
from rsg.shell.keys import KeyMap, chord_plan
from rsg.shell.pause import PAUSE_SCREENS as VARIANT_SCREENS
from rsg.shell.pause import PauseKeys
from rsg.shell.window import GameWindow

from .aim import AimGain, CountAccumulator, look_deltas, require_gain, screen_aim_deltas
from .view import CONTAINER_SCREENS, PAUSE_SCREENS, PixelView

R = TypeVar("R")

MOVEMENT_FIELDS: tuple[str, ...] = ("forward", "back", "left", "right", "jump", "sneak", "sprint")
BUTTON_FIELDS: dict[str, str] = {"attack": "attack", "use": "use"}
NEUTRAL_WIDGET = "screen.neutral"
CORNER_PX = (6.0, 6.0)  # frame pixels: the content's top-left corner, outside every panel
CRAFT_OUTPUT_SLOT = 0  # the result slot of the inventory and crafting-table screens (protocol slot id)
MOUSE_LOGICAL: dict[MouseButton, str] = {MouseButton.LEFT: "attack", MouseButton.RIGHT: "use", MouseButton.MIDDLE: "pick_item"}
LEAVES_PAUSE_WIDGETS: frozenset[str] = frozenset({"pause_menu.back_to_game"})
"""Widgets whose click resumes the world: only the PauseController resumes (Escape via PauseKeys)."""
NO_PAUSE_SCREENS: frozenset[ScreenType] = frozenset({ScreenType.TITLE, ScreenType.LOADING, ScreenType.DEATH, ScreenType.CREDITS})
"""Screens with no world to pause (Escape is ignored, or ends the credits)."""
FOV_DYNAMIC_LOGICAL: tuple[str, ...] = ("sprint", "use")
"""Held, these scale the rendered FOV (sprint, bow draw); 1.16.1 has no FOV Effects option to turn that off."""


@dataclass(frozen=True)
class PixelTuning:
    """Timings and tolerances of the pixel actuator (seconds / degrees)."""

    tick_s: float = 1.0 / TICKS_PER_SECOND
    facing_max_age_s: float = 0.25
    screen_max_age_s: float = 0.25
    look_tolerance_deg: float = 0.15  # F3 prints the facing to 0.1 degree
    look_max_corrections: int = 3
    turn_settle_s: float = 0.08  # a rendered frame after the turn before re-reading F3 (live 1.16.1 on macOS: 20-53 ms post-to-visible)
    key_tap_s: float = 0.03  # press-to-release of a tapped key (spans a client frame)
    key_settle_s: float = 0.1  # a tapped key acts on the next client tick (<= 50 ms) and then renders; captures wait this long (live: stale HUD up to ~70 ms)
    cursor_settle_s: float = 0.03  # after a cursor move, before the click
    click_hold_s: float = 0.03
    recipe_click_gap_s: float = 0.08
    screen_settle_s: float = 0.08  # after opening / closing a screen
    screen_verify_attempts: int = 3  # re-reads (screen_settle_s apart) before a screen change counts as failed
    recipe_output_wait_s: float = 1.5  # after a recipe click, how long the grid may take to show the result
    relock_primer_gap_s: float = 0.025  # between the +1/-1 primer counts sent after the client re-locked the cursor
    park_cursor: bool = True  # park the cursor on screen.neutral after container clicks


def _guard(name: str) -> Callable[[Callable[..., Awaitable[PrimitiveResult]]], Callable[..., Awaitable[PrimitiveResult]]]:
    """Map situational shell errors to failures with registered reasons (others propagate)."""

    def deco(fn: Callable[..., Awaitable[PrimitiveResult]]) -> Callable[..., Awaitable[PrimitiveResult]]:
        @functools.wraps(fn)
        async def wrapper(self: "PixelActuator", *args: Any, **kw: Any) -> PrimitiveResult:
            try:
                return await fn(self, *args, **kw)
            except FocusLost as exc:
                return PrimitiveResult.failure("pixel.focus_lost", detail={"primitive": name, "message": str(exc)})
            except InputKilled as exc:
                return PrimitiveResult.failure("pixel.killed", detail={"primitive": name, "message": str(exc)})
            except GeometryChanged as exc:
                self.controller.release_all("window changed", focused=False, batch=name)
                return PrimitiveResult.failure("pixel.window_changed", detail={"primitive": name, "message": str(exc)})

        return wrapper

    return deco


class PixelActuator:
    """Actuator protocol implementation over OS input (see the module docstring)."""

    def __init__(
        self,
        *,
        controller: InputController,
        keymap: KeyMap,
        window: GameWindow,
        view: PixelView,
        policy: InputPolicy,
        pause_keys: PauseKeys,
        gain: AimGain | None = None,
        tuning: PixelTuning | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        wall: Callable[[], float] = time.monotonic,
        macos: bool | None = None,
        has_screen_channel: bool = True,
        known_widgets: frozenset[str] = frozenset(),
    ) -> None:
        self.controller = controller
        self.keymap = keymap
        self.window = window
        self.view = view
        self.policy = policy
        self.pause_keys = pause_keys
        self.gain = gain
        self.tuning = tuning or PixelTuning()
        self._sleep = sleep
        self._wall = wall
        self.macos = (sys.platform == "darwin") if macos is None else macos
        self.has_screen_channel = has_screen_channel
        self.known_widgets = known_widgets
        self.observe: Callable[[], Awaitable[Observation]] | None = None
        self._acc = CountAccumulator()
        self._close_token = controller.issue_reservation("screen_close")
        self._managed = frozenset(keymap.physical(f) for f in MOVEMENT_FIELDS) | frozenset(keymap.physical(b) for b in BUTTON_FIELDS.values())
        # The client swallows the first motion event after it (re)locks the cursor (Mouse.lockCursor
        # sets hasResolutionChanged, and onCursorPos only re-bases on the next event). Live run
        # 2026-10-06: every turn right after a pause/resume, and the first turn of a session, was
        # lost whole. The next turn is preceded by a +1/-1 primer pair while this is True.
        self.relock_pending = True

    # -- observation helpers ------------------------------------------------------------------------------
    async def _refresh(self) -> None:
        if self.observe is not None:
            await self.observe()

    async def _screen(self, *, force: bool = False) -> ScreenState | None:
        """The current screen: the cached reading when younger than ``screen_max_age_s`` (unless
        ``force``), else a fresh frame. None when it cannot be read."""
        st = None if force else self.view.fresh_screen(self.tuning.screen_max_age_s)
        if st is None:
            await self._refresh()
            st = self.view.fresh_screen(self.tuning.screen_max_age_s)
        return st

    async def _facing(self) -> Any:
        """A facing read after the last turn rendered (a fresh frame when needed), or None."""
        f = self.view.fresh_facing(self.tuning.facing_max_age_s)
        if f is None:
            v = self.view
            if v.turned_wall is not None:
                wait = v.turned_wall + v.turn_latency() - self._wall()
                if wait > 0:
                    await self._sleep(wait)
            await self._refresh()
            f = self.view.fresh_facing(self.tuning.facing_max_age_s)
        return f

    async def _await_screen(self, ok: Callable[[ScreenState], bool]) -> tuple[bool, ScreenState | None]:
        """Re-read the screen until ``ok`` holds (``screen_verify_attempts`` fresh reads)."""
        st: ScreenState | None = None
        for i in range(max(1, self.tuning.screen_verify_attempts)):
            if i:
                await self._sleep(self.tuning.screen_settle_s)
            st = await self._screen(force=True)
            if st is not None and ok(st):
                return True, st
        return False, st

    async def _camera_free(self) -> PrimitiveResult | None:
        """None when the camera can turn (the in-game view is confirmed); else a failure.

        Without a SCREEN source (a test or reduced body) the check cannot be made and is skipped.
        """
        if not self.has_screen_channel:
            return None
        st = await self._screen()
        if st is None:
            return PrimitiveResult.failure("pixel.not_in_game", detail={"screen": None})
        if st.screen is not ScreenType.IN_GAME:
            return PrimitiveResult.failure("pixel.not_in_game", detail={"screen": st.screen.value})
        return None

    # -- turning --------------------------------------------------------------------------------------------
    async def turn_counts(self, dx: int, dy: int, *, name: str = "turn") -> None:
        """Raw relative counts (calibration and self-test use this directly).

        NotConfigured when the input backend cannot turn a captured camera. Marks every
        facing read before this move invalid (also when the batch fails part way).
        """
        if not self.controller.supports_relative_motion:
            raise NotConfigured("body_pixel.aim_gain", "camera turns need the Quartz input backend (relative motion with delta fields)", doc="docs/ENABLING.md#os-permissions")
        try:
            async with self.controller.batch(name) as b:
                if self.relock_pending:
                    # absorbed by the client's re-base (at worst the pair nets one count, which closed-loop aiming corrects)
                    b.move_relative(1, 0)
                    await b.sleep(self.tuning.relock_primer_gap_s, game=False)
                    b.move_relative(-1, 0)
                    await b.sleep(self.tuning.relock_primer_gap_s, game=False)
                    self.relock_pending = False
                b.move_relative(dx, dy)
        finally:
            self.view.mark_turned()

    def note_cursor_released(self) -> None:
        """A screen (pause menu, inventory, chat ...) took the cursor: the next turn re-primes it."""
        self.relock_pending = True

    def _exact_counts(self, dyaw: float, dpitch: float) -> tuple[float, float] | None:
        """Counts from the practice mod's exact degrees per count (``input.engage``: its look events
        go through the vanilla sensitivity formula, so one relative turn lands within half a count,
        0.075 deg at sensitivity 0.5). None on OS input, where the calibrated gain is the only model.
        Live 2026-10-08: turning through the calibrated gain (copied from a render sibling) landed a
        little off, and every look_to then crawled through move-pause-check corrections for 1-2 s."""
        info = getattr(getattr(self.controller, "backend", None), "engage_info", None) or {}
        dpc = info.get("deg_per_count")
        if not isinstance(dpc, (int, float)) or dpc <= 0:
            return None
        fy = dpitch / dpc
        return dyaw / dpc, (-fy if info.get("invert_y") else fy)

    async def _turn_degrees(self, dyaw: float, dpitch: float, name: str) -> tuple[int, int]:
        exact = self._exact_counts(dyaw, dpitch)
        fx, fy = exact if exact is not None else require_gain(self.gain).counts(dyaw, dpitch)
        dx, dy = self._acc.take(fx, fy)
        if dx or dy:
            await self.turn_counts(dx, dy, name=name)
        return dx, dy

    async def turn_degrees(self, dyaw: float, dpitch: float, *, name: str = "turn") -> tuple[int, int]:
        """One open-loop relative turn through the aim gain (no camera check, no settle, no read);
        the counts sent. The instant survey sweep uses it between frame grabs."""
        return await self._turn_degrees(dyaw, dpitch, name)

    @_guard("look")
    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult:
        blocked = await self._camera_free()
        if blocked is not None:
            return blocked
        if mode is LookMode.REL:
            dx, dy = await self._turn_degrees(yaw_deg, pitch_deg, "look.rel")
            return PrimitiveResult.success(detail={"counts": [dx, dy], "verified": False})
        current = await self._facing()
        if current is None:
            return PrimitiveResult.failure("pixel.facing_unknown")
        tol = self.tuning.look_tolerance_deg
        sent = [0, 0]
        turns = 0
        while True:
            d = look_deltas(current, yaw_deg, pitch_deg)
            residual = [d.dyaw_deg, d.dpitch_deg]
            if abs(d.dyaw_deg) <= tol and abs(d.dpitch_deg) <= tol:
                return PrimitiveResult.success(detail={"counts": sent, "residual_deg": residual, "turns": turns, "corrections": max(0, turns - 1), "verified": True})
            if turns > self.tuning.look_max_corrections:
                return PrimitiveResult.failure("pixel.look_residual", detail={"counts": sent, "residual_deg": residual, "turns": turns})
            dx, dy = await self._turn_degrees(d.dyaw_deg, d.dpitch_deg, "look.abs")
            sent[0] += dx
            sent[1] += dy
            turns += 1
            await self._sleep(self.tuning.turn_settle_s)
            self.view.facing_wall = None  # force a fresh read
            nxt = await self._facing()
            if nxt is None:
                return PrimitiveResult.failure("pixel.facing_unknown", detail={"counts": sent, "turns": turns, "note": "F3 facing unreadable after the turn"})
            current = nxt

    @_guard("aim_at_screen")
    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult:
        blocked = await self._camera_free()
        if blocked is not None:
            return blocked
        size = self.view.frame_size
        if size is None:
            await self._refresh()
            size = self.view.frame_size
        if size is None:
            return PrimitiveResult.failure("pixel.out_of_frame", detail={"message": "no frame captured yet"})
        if not (0.0 <= px <= size[0] and 0.0 <= py <= size[1]):
            return PrimitiveResult.failure("pixel.out_of_frame", detail={"px": [px, py], "frame": list(size)})
        dynamic = sorted(k for k in (self.keymap.physical(f) for f in FOV_DYNAMIC_LOGICAL) if k in self.controller.held)
        if dynamic:
            return PrimitiveResult.failure("pixel.fov_dynamic", detail={"held": dynamic, "note": "sprinting / drawing a bow scales the rendered FOV; release, or verify with look ABS"})
        facing = await self._facing()  # read after the last turn, or None (a level camera is assumed)
        d = screen_aim_deltas(px, py, size, self.view.fov_deg, facing.pitch if facing is not None else None)
        dx, dy = await self._turn_degrees(d.dyaw_deg, d.dpitch_deg, "aim_at_screen")
        return PrimitiveResult.success(
            detail={"counts": [dx, dy], "dyaw_deg": d.dyaw_deg, "dpitch_deg": d.dpitch_deg, "assumed_level": d.assumed_level, "clamped": d.clamped, "fov_deg": self.view.fov_deg}
        )

    # -- held keys --------------------------------------------------------------------------------------------
    def _wanted(self, keys: KeyState) -> frozenset[str]:
        want = {self.keymap.physical(f) for f in MOVEMENT_FIELDS if getattr(keys, f)}
        want |= {self.keymap.physical(b) for f, b in BUTTON_FIELDS.items() if getattr(keys, f)}
        return frozenset(want)

    @_guard("set_keys")
    async def set_keys(self, keys: KeyState) -> PrimitiveResult:
        want = self._wanted(keys)
        if want:
            blocked = await self._camera_free()
            if blocked is not None:
                return blocked
        async with self.controller.batch("set_keys") as b:
            b.hold_only(want, self._managed)
        return PrimitiveResult.success(detail={"held": sorted(want)})

    async def refresh_held(self) -> None:
        """Re-assert the held keys with the input watchdog (:meth:`rsg.shell.input.InputController.refresh_held`)."""
        self.controller.refresh_held()

    @_guard("move")
    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        duration = ticks * self.tuning.tick_s
        if duration > self.controller.max_hold_s:
            return PrimitiveResult.failure("pixel.hold_limit", detail={"seconds": duration, "max_hold_s": self.controller.max_hold_s})
        blocked = await self._camera_free()
        if blocked is not None:
            return blocked
        want = self._wanted(keys)
        t0 = self._wall()
        async with self.controller.batch("move") as b:
            b.hold_only(want, self._managed)
            await b.sleep(duration)
            b.hold_only(frozenset(), self._managed)
        return PrimitiveResult.success(ticks_elapsed=int(round((self._wall() - t0) / self.tuning.tick_s)), detail={"held": sorted(want)})

    async def _hold_button(self, logical: str, hold_ticks: int, name: str) -> PrimitiveResult:
        duration = max(1, hold_ticks) * self.tuning.tick_s
        if duration > self.controller.max_hold_s:
            return PrimitiveResult.failure("pixel.hold_limit", detail={"seconds": duration})
        blocked = await self._camera_free()
        if blocked is not None:
            return blocked
        key = self.keymap.physical(logical)
        t0 = self._wall()
        try:
            async with self.controller.batch(name) as b:
                b.press(key)
                await b.sleep(duration)
                b.release(key)
        finally:
            # a use or a click changes what is rendered (a filled bucket, a placed block): frames captured before it
            # must not be read as its result (live 2026-10-13: a stale HUD after a bucket fill made the model use the
            # bucket again, which poured the lava back out)
            self.view.mark_input()
        return PrimitiveResult.success(ticks_elapsed=int(round((self._wall() - t0) / self.tuning.tick_s)))

    @_guard("attack")
    async def attack(self, hold_ticks: int) -> PrimitiveResult:
        return await self._hold_button("attack", hold_ticks, "attack")

    @_guard("use")
    async def use(self, hold_ticks: int) -> PrimitiveResult:
        return await self._hold_button("use", hold_ticks, "use")

    async def _tap_logical(self, logical: str, name: str, *, need_game: bool = True) -> PrimitiveResult:
        if need_game:
            blocked = await self._camera_free()
            if blocked is not None:
                return blocked
        key = self.keymap.physical(logical)
        try:
            async with self.controller.batch(name) as b:
                b.press(key)
                await b.sleep(self.tuning.key_tap_s)
                b.release(key)
        finally:
            self.view.mark_input()  # frames captured before the tap rendered must not be read as its result
        return PrimitiveResult.success()

    @_guard("select_slot")
    async def select_slot(self, slot: int) -> PrimitiveResult:
        return await self._tap_logical(f"hotbar.{slot + 1}", "select_slot")

    @_guard("pick_block")
    async def pick_block(self) -> PrimitiveResult:
        """Survival pick block: the targeted block's item into the hand from the inventory (the middle mouse button)."""
        return await self._tap_logical("pick_item", "pick_block")

    @_guard("drop")
    async def drop(self, stack: bool) -> PrimitiveResult:
        if stack:
            if self.macos:
                return PrimitiveResult.failure("pixel.drop_stack_unsafe")
            blocked = await self._camera_free()
            if blocked is not None:
                return blocked
            async with self.controller.batch("drop.stack") as b:
                b.press("left.control")
                b.press(self.keymap.physical("drop"))
                await b.sleep(self.tuning.key_tap_s)
                b.release(self.keymap.physical("drop"))
                b.release("left.control")
            return PrimitiveResult.success()
        return await self._tap_logical("drop", "drop")

    @_guard("swap_offhand")
    async def swap_offhand(self) -> PrimitiveResult:
        return await self._tap_logical("swap_offhand", "swap_offhand")

    # -- screens ----------------------------------------------------------------------------------------------
    @_guard("open_inventory")
    async def open_inventory(self) -> PrimitiveResult:
        self.relock_pending = True  # the cursor is released / re-locked by this screen change
        res = await self._tap_logical("inventory", "open_inventory")
        if not res.ok:
            return res
        await self._sleep(self.tuning.screen_settle_s)
        await self._park_corner()
        self.view.screen_wall = None
        if not self.has_screen_channel:
            return PrimitiveResult.success(detail={"verified": False})
        ok, st = await self._await_screen(lambda s: s.screen is ScreenType.INVENTORY)
        if not ok:
            return PrimitiveResult.failure("pixel.screen_not_opened", detail={"expected": ScreenType.INVENTORY.value, "screen": st.screen.value if st else None})
        parked = await self.park_cursor(st)
        return PrimitiveResult.success(detail={"verified": True, "parked": parked})

    async def _park_corner(self) -> None:
        """Move the cursor to the content's top-left corner (no slot or widget there) before the opened screen is read.

        The client centres the cursor on main slot 13; an item there shows a tooltip, and a large one (a tool's attribute
        lines) hides the panel enough that the screen never reads as the inventory, so park_cursor (which needs that read)
        never ran (live 2026-10-24 EC2 i1: 'pixel.screen_not_opened' on every open, then 'not_in_game' behind the open
        inventory, which read as the credits)."""
        if not self.tuning.park_cursor:
            return
        try:
            geo = self._verified_geometry()
        except Exception:  # noqa: BLE001 - no window geometry: the read goes on unparked
            return
        if not geo.contains_frame_px(*CORNER_PX):
            return
        async with self.controller.batch("park_corner") as b:
            b.move_to(*geo.frame_to_screen(*CORNER_PX))
            await b.sleep(self.tuning.cursor_settle_s, game=False)
        self.view.cursor_px = CORNER_PX
        self.view.cursor_centred = False

    async def park_after_open(self) -> bool:
        """After a right-click on a container block (a furnace, a chest, a crafting table): when a screen did open, park
        the cursor in the corner and then on the screen's neutral spot, as open_inventory does. Live 2026-10-27 EC2 i2: the
        client centred the cursor on a stone sword in the furnace's main rows; its tooltip covered the panel, the screen
        read as the credits (158 views) and every furnace click was refused, so no iron was smelted. Nothing moves when the
        screen still reads in game (a pointer motion there turns the camera). True when it parked."""
        if not self.tuning.park_cursor or not self.has_screen_channel:
            return False
        await self._sleep(self.tuning.screen_settle_s)
        st = await self._screen(force=True)
        if st is None or st.screen is ScreenType.IN_GAME:
            return False
        self.relock_pending = True  # the cursor is re-locked when this screen closes
        await self._park_corner()
        self.view.screen_wall = None
        ok, st = await self._await_screen(lambda x: x.screen not in (ScreenType.IN_GAME, ScreenType.CREDITS, ScreenType.UNKNOWN))
        if ok:
            await self.park_cursor(st)
        return True

    async def park_cursor(self, st: ScreenState | None) -> bool:
        """Move the cursor onto ``screen.neutral`` without clicking.

        The client centres the released cursor when a screen opens; in the 1.16.1 inventory
        that is on main slot 13, whose hover highlight (and tooltip) made the slot unreadable
        (live run 2026-10-06). Returns False when the screen offers no neutral spot.
        """
        if st is None or not self.tuning.park_cursor:
            return False
        park = self._widget_centre(st, NEUTRAL_WIDGET)
        if park is None:
            return False
        geo = self._verified_geometry()
        if not geo.contains_frame_px(*park):
            return False
        async with self.controller.batch("park_cursor") as b:
            # twice: on X11 the client's own centring warps the pointer, and that motion event can arrive after the first
            # move (live 2026-10-24 EC2: inventories opened by rereads kept the cursor on main slot 13; its tooltip hid the
            # first main row and read as the credits screen, so the close was refused and the pilot was stuck)
            for _ in range(2):
                b.move_to(*geo.frame_to_screen(*park))
                await b.sleep(self.tuning.cursor_settle_s, game=False)
            self.view.cursor_px = park
            self.view.cursor_centred = False
        self.view.screen_wall = None
        return True

    @_guard("close_screen")
    async def close_screen(self) -> PrimitiveResult:
        self.relock_pending = True  # the cursor is released / re-locked by this screen change
        st = await self._screen(force=True)
        if st is None:
            return PrimitiveResult.failure("pixel.cannot_close", detail={"screen": None})
        if st.screen is ScreenType.IN_GAME:
            return PrimitiveResult.success(detail={"already": "in_game"})
        if st.screen in CONTAINER_SCREENS:
            res = await self._tap_logical("inventory", "close_screen", need_game=False)
        elif st.screen in (ScreenType.CHAT, ScreenType.UNKNOWN, ScreenType.CREDITS):
            # Esc closes chat, and any screen no reader knows (a villager's trades, an anvil, a brewing stand: live
            # 2026-10-23 RSGW-56, a use on a villager opened its trades; the close was refused as 'unknown' for 10+ min).
            # 'Credits' too: Esc skips the real end poem, and an inventory under an item tooltip reads as credits (its
            # green attribute lines on a dark frame; live 2026-10-24 EC2 i1: refused for 7 min, every action not_in_game)
            async with self.controller.batch(f"close_screen.{st.screen.value}") as b:
                b.tap("escape", reservation=self._close_token)
            res = PrimitiveResult.success()
        else:
            return PrimitiveResult.failure("pixel.cannot_close", detail={"screen": st.screen.value})
        if not res.ok:
            return res
        await self._sleep(self.tuning.screen_settle_s)
        self.view.screen_wall = None
        ok, after = await self._await_screen(lambda s: s.screen is ScreenType.IN_GAME)
        if not ok and st.screen in (ScreenType.UNKNOWN, ScreenType.CREDITS) and after is not None and after.screen in (ScreenType.PAUSE_MENU, ScreenType.PAUSE_F3ESC):
            # the 'unknown' read was the game itself and that Esc paused it: Esc again resumes
            async with self.controller.batch("close_screen.unpause") as b:
                b.tap("escape", reservation=self._close_token)
            await self._sleep(self.tuning.screen_settle_s)
            self.view.screen_wall = None
            await self._await_screen(lambda s: s.screen is ScreenType.IN_GAME)
            return PrimitiveResult.failure("pixel.cannot_close", detail={"screen": "in_game?", "was": "unknown (a misread game view: the Esc paused it, a second Esc resumed)"})
        if not ok:
            return PrimitiveResult.failure("pixel.cannot_close", detail={"screen": after.screen.value if after else None, "was": st.screen.value})
        return PrimitiveResult.success(detail={"closed": st.screen.value})

    def _widget_centre(self, st: ScreenState, widget: str) -> tuple[float, float] | None:
        rect = st.widgets.get(widget)
        if rect is None:
            # ``options.fov.<value>``: the point on the slider's track that sets that value
            from rsg.perception.gui.sliders import parse_slider_target, slider_target_px

            target = parse_slider_target(widget)
            slider = st.widgets.get(target[0].widget) if target is not None else None
            if target is None or slider is None:
                return None
            return slider_target_px(slider, target[0], target[1])
        return rect.x + rect.w / 2.0, rect.y + rect.h / 2.0

    def _verified_geometry(self) -> Any:
        """The window geometry re-listed from the window server right now.

        A window the operator merely moved (same id and pixel size) is adopted: frame pixels
        are content-relative, so the click lands where the frame showed it. Closed, resized or
        replaced windows raise GeometryChanged (``pixel.window_changed``).
        """
        try:
            return self.window.verify()
        except GeometryChanged:
            now = self.window.current()
            if now is None or not now.on_screen:
                raise
            return self.window.relocated(now)

    async def _click_at(self, px: float, py: float, button: MouseButton, shift: bool, name: str, *, park: tuple[float, float] | None = None) -> PrimitiveResult | None:
        """Move the real cursor to frame pixel (px, py), click, and optionally park it afterwards.

        The window position is re-verified first, so the real cursor never lands outside the
        game window (on another application). Returns a failure when the target or the park
        point lies outside the window's content, else None. Parking on ``screen.neutral``
        keeps the hovered-slot tooltip from covering the next inventory read (M04).
        """
        geo = self._verified_geometry()
        for point in [(px, py)] + ([park] if park is not None else []):
            if not geo.contains_frame_px(*point):
                return PrimitiveResult.failure("pixel.out_of_frame", detail={"px": list(point), "frame": list(geo.size_px)})
        sx, sy = geo.frame_to_screen(px, py)
        key = self.keymap.physical(MOUSE_LOGICAL[button])
        shift_key = "left.shift"
        self.view.mark_input()  # (again below) a read right after the click must see its result
        async with self.controller.batch(name, pins=False) as b:  # a pinned crouch is a held shift: no shift-click unless asked
            b.move_to(sx, sy)
            self.view.cursor_px = (px, py)
            self.view.cursor_centred = False
            await b.sleep(self.tuning.cursor_settle_s, game=False)
            if shift:
                b.press(shift_key)
            b.press(key)
            await b.sleep(self.tuning.click_hold_s)
            b.release(key)
            if shift:
                b.release(shift_key)
            if park is not None and self.tuning.park_cursor:
                b.move_to(*geo.frame_to_screen(*park))
                self.view.cursor_px = park
                self.view.cursor_centred = False
        self.view.mark_input()
        return None

    @_guard("gui_click")
    async def gui_click(self, slot_id: int, button: MouseButton, shift: bool) -> PrimitiveResult:
        st = await self._screen()
        if st is None or st.screen not in CONTAINER_SCREENS:
            return PrimitiveResult.failure("pixel.widget_not_visible", detail={"screen": st.screen.value if st else None, "slot": slot_id})
        centre = self._widget_centre(st, f"slot.{slot_id}")
        if centre is None:
            return PrimitiveResult.failure("pixel.widget_not_visible", detail={"slot": slot_id, "screen": st.screen.value})
        bad = await self._click_at(*centre, button, shift, "gui_click", park=self._widget_centre(st, NEUTRAL_WIDGET))
        if bad is not None:
            return bad
        self.view.screen_wall = None
        return PrimitiveResult.success(detail={"clicked_px": list(centre), "cursor_px": list(self.view.cursor_px or centre)})

    @_guard("click_widget")
    async def click_widget(self, widget_id: str) -> PrimitiveResult:
        st = await self._screen()
        if st is None:
            return PrimitiveResult.failure("pixel.widget_not_visible", detail={"widget": widget_id, "screen": None})
        self.policy.check_widget(widget_id, self.view.screen_menu or st.screen.value, self.known_widgets or None)
        if widget_id in LEAVES_PAUSE_WIDGETS:
            raise InputDenied(f"{widget_id} resumes the world; only the PauseController resumes (Escape through PauseKeys)")
        centre = self._widget_centre(st, widget_id)
        if centre is None:
            return PrimitiveResult.failure("pixel.widget_not_visible", detail={"widget": widget_id, "screen": st.screen.value})
        bad = await self._click_at(*centre, MouseButton.LEFT, False, "click_widget")
        if bad is not None:
            return bad
        await self._sleep(self.tuning.screen_settle_s)
        self.view.screen_wall = None
        return PrimitiveResult.success(detail={"cursor_px": list(centre)})

    async def _await_output(self) -> tuple[bool, ScreenState | None]:
        """Re-read until the craft output slot shows something, for up to ``recipe_output_wait_s``
        (the server fills the grid; live 1.16.1 on a crafting table took longer than 0.5 s)."""
        deadline = self._wall() + self.tuning.recipe_output_wait_s
        st: ScreenState | None = None
        while True:
            st = await self._screen(force=True)
            sl = st.slots.get(CRAFT_OUTPUT_SLOT) if st is not None else None
            if sl is not None and sl.state is not SlotState.EMPTY:
                return True, st
            if self._wall() >= deadline:
                return False, st
            await self._sleep(max(self.tuning.screen_settle_s, 0.02))

    @_guard("recipe_book_craft")
    async def recipe_book_craft(self, item_id: str, count: int) -> PrimitiveResult:
        if count < 1:
            raise ValueError("count must be at least 1")
        st = await self._screen()
        if st is None or st.screen not in (ScreenType.INVENTORY, ScreenType.CRAFTING_TABLE, ScreenType.FURNACE):
            return PrimitiveResult.failure("pixel.widget_not_visible", detail={"screen": st.screen.value if st else None})
        if not st.recipe_book_open:
            return PrimitiveResult.failure("pixel.recipe_book_closed")
        widget = recipe_widget(item_id)
        centre = self._widget_centre(st, widget)
        if centre is None:
            # the book's recipe buttons can lag the panel by a frame or two after it opens (live
            # run 2026-10-06: oak_planks missing from the first read, present right after)
            ok, st2 = await self._await_screen(lambda s: widget in s.widgets)
            if ok and st2 is not None:
                st, centre = st2, self._widget_centre(st2, widget)
        if centre is None:
            return PrimitiveResult.failure("pixel.widget_not_visible", detail={"widget": widget})
        park = self._widget_centre(st, NEUTRAL_WIDGET)
        # ``count`` is the number of RESULT ITEMS wanted (what the sim body and motor.craft
        # mean). A recipe click only moves one set of ingredients into the grid (a server round
        # trip); the craft happens when the result is taken. Shift-clicking the output of a grid
        # that holds exactly one set crafts exactly one batch into the inventory (never
        # craft-all). The batch size is read off the output slot, so 4 sticks are one click, not
        # four (live run 2026-10-06: without the take the book never crafted; with one click per
        # item, 4 sticks became 16 and ate the planks). Furnaces have no output to take.
        if st.screen is ScreenType.FURNACE:
            for i in range(count):
                bad = await self._click_at(*centre, MouseButton.LEFT, False, "recipe_book_craft", park=park if i + 1 == count else None)
                if bad is not None:
                    return bad
                if i + 1 < count:
                    await self._sleep(self.tuning.recipe_click_gap_s)
            self.view.screen_wall = None
            return PrimitiveResult.success(detail={"widget": widget, "clicks": count, "taken": 0})
        output = self._widget_centre(st, f"slot.{CRAFT_OUTPUT_SLOT}")
        if output is None:
            return PrimitiveResult.failure("pixel.widget_not_visible", detail={"widget": f"slot.{CRAFT_OUTPUT_SLOT}"})
        made = clicks = taken = 0
        stop = ""
        while made < count and clicks < count:
            if clicks:
                await self._sleep(self.tuning.recipe_click_gap_s)
            # park right after the click: the hovered recipe button's tooltip covers the crafting
            # table's output slot (live run 2026-10-06: the result was never seen while hovering)
            bad = await self._click_at(*centre, MouseButton.LEFT, False, "recipe_book_craft", park=park)
            if bad is not None:
                return bad
            clicks += 1
            filled, after = await self._await_output()
            out = after.slots.get(CRAFT_OUTPUT_SLOT) if after is not None else None
            if not filled or out is None:
                stop = "no result in the output slot (ingredients missing)"
                break
            bad = await self._click_at(*output, MouseButton.LEFT, True, "recipe_book_take", park=park)
            if bad is not None:
                return bad
            taken += 1
            if out.stack is None:
                stop = "output slot unreadable; one batch taken"
                break
            made += max(1, out.stack.count)
        self.view.screen_wall = None
        return PrimitiveResult.success(detail={"widget": widget, "clicks": clicks, "taken": taken, "made_seen": made, "stop": stop})

    @_guard("press_chord")
    async def press_chord(self, chord: Chord) -> PrimitiveResult:
        if chord in PAUSE_ONLY_CHORDS:
            raise InputDenied(f"{chord.value} is reserved for the PauseController")
        self.policy.check_chord(chord)
        blocked = await self._camera_free()
        if blocked is not None:
            return blocked  # a screen is open: F3 combos are ignored, pie digits would swap the hovered slot
        plan = chord_plan(chord, self.keymap)
        async with self.controller.batch(f"chord.{chord.value}") as b:
            pressed: list[str] = []
            try:
                for k in plan.hold:
                    if k not in self.controller.held:
                        b.press(k)
                        pressed.append(k)
                b.press(plan.tap)
                await b.sleep(self.tuning.key_tap_s)
                b.release(plan.tap)
            finally:
                for k in reversed(pressed):
                    b.release(k)
        if chord is Chord.F3_B and self.view.hitboxes_on is not None:
            self.view.hitboxes_on = not self.view.hitboxes_on
        if chord is Chord.F3 and self.view.f3_visible is not None:
            self.view.f3_visible = not self.view.f3_visible
        detail: dict[str, Any] = {"keys": list(plan.keys)}
        if chord.value.startswith("pie+") and plan.tap.isdigit() and plan.tap != "0":
            detail["hotbar_slot_selected"] = int(plan.tap) - 1  # 1.16.1 also fires the hotbar binding
        return PrimitiveResult.success(detail=detail)

    # -- always legal -------------------------------------------------------------------------------------------
    async def release_all(self) -> PrimitiveResult:
        # the crouch of sneak mode stays held between actions (hold_sneak); the safety paths still release it
        released = self.controller.release_all(keep_pinned=True)
        return PrimitiveResult.success(detail={"released": released})

    @property
    def sneak_pinned(self) -> bool:
        """The crouch key is pinned (sneak mode, :meth:`hold_sneak`)."""
        return self.keymap.physical("sneak") in self.controller.pinned

    async def hold_sneak(self, on: bool) -> PrimitiveResult:
        """Sneak mode: pin the crouch key (held across actions and decisions, pressed again by every batch) or unpin and
        release it."""
        key = self.keymap.physical("sneak")
        if on:
            self.controller.pin(key)
            async with self.controller.batch("hold_sneak"):
                pass  # the batch presses the pinned key now
        else:
            self.controller.unpin(key)
        return PrimitiveResult.success(detail={"sneak_held": bool(on)})

    @_guard("pause")
    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        self.relock_pending = True  # the cursor is released / re-locked by this screen change
        st = await self._screen(force=True)
        if st is not None and st.screen in PAUSE_SCREENS:
            if st.screen is VARIANT_SCREENS[variant]:
                self.view.request_pause(variant)
                return PrimitiveResult.success(detail={"already": st.screen.value})
            # paused with the other variant (e.g. the client's own Esc menu on focus loss):
            # resume, then pause with the requested one, so the accounting names the real variant
            await self.pause_keys.press_resume()
            ok, after = await self._await_screen(lambda s: s.screen is ScreenType.IN_GAME)
            if not ok:
                return PrimitiveResult.failure("pixel.cannot_pause", detail={"screen": after.screen.value if after else None, "was": st.screen.value, "variant": variant.value})
            st = after
        if st is not None and st.screen in NO_PAUSE_SCREENS:
            return PrimitiveResult.failure("pixel.cannot_pause", detail={"screen": st.screen.value})
        if st is not None and st.screen in CONTAINER_SCREENS:
            await self._tap_logical("inventory", "pause.close_container", need_game=False)
            await self._sleep(self.tuning.screen_settle_s)
        elif st is not None and st.screen is ScreenType.CHAT:
            async with self.controller.batch("pause.close_chat") as b:
                b.tap("escape", reservation=self._close_token)
            await self._sleep(self.tuning.screen_settle_s)
        # IN_GAME, or a screen Escape cannot hurt (unread, unknown, options): press and let the
        # PauseController's pixel confirmation judge (the alarm pause must not depend on perception)
        self.controller.release_all()
        await self.pause_keys.press_pause(variant)
        self.view.request_pause(variant)
        self.view.screen_wall = None
        return PrimitiveResult.success(detail={"variant": variant.value, "from": st.screen.value if st is not None else None})

    @_guard("resume")
    async def resume(self) -> PrimitiveResult:
        self.relock_pending = True  # the cursor is released / re-locked by this screen change
        st = await self._screen(force=True)
        if st is not None and st.screen is ScreenType.IN_GAME:
            self.view.request_pause(None)
            return PrimitiveResult.success(detail={"already": "in_game"})
        if st is None or st.screen not in PAUSE_SCREENS:
            return PrimitiveResult.failure("pixel.not_paused", detail={"screen": st.screen.value if st else None})
        await self.pause_keys.press_resume()
        self.view.request_pause(None)
        self.view.screen_wall = None
        return PrimitiveResult.success()

    async def wait_ticks(self, ticks: int) -> PrimitiveResult:
        ticker = getattr(self.controller, "ticker", None)
        if ticker is not None:  # lockstep: exactly these ticks pass, the world frozen before and after
            return PrimitiveResult.success(ticks_elapsed=await ticker.pass_ticks(max(0, int(ticks))))
        t0 = self._wall()
        await self._sleep(max(0, ticks) * self.tuning.tick_s)
        return PrimitiveResult.success(ticks_elapsed=int(round((self._wall() - t0) / self.tuning.tick_s)))

    async def query_paused(self) -> bool | None:
        return None  # pixel bodies confirm from the frame

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        self.controller.release_all()


__all__ = ["BUTTON_FIELDS", "FOV_DYNAMIC_LOGICAL", "LEAVES_PAUSE_WIDGETS", "MOVEMENT_FIELDS", "NO_PAUSE_SCREENS", "PixelActuator", "PixelTuning"]
