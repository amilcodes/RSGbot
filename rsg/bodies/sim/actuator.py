"""The SimBody actuator and its exact tick source.

Parity rule: like a real keyboard/mouse actuator, a primitive reports success when the
*input* was performed, not when the game reacted as hoped. Whether a block broke, a pearl
landed or a craft happened is learned from the observation channels, as on a pixel body.
Failures are reserved for inputs that cannot be performed (dead player, no open screen,
unknown slot or widget, unsupported input). ``SimConfig.report_effects`` adds a short
effect summary to ``PrimitiveResult.detail`` for debugging only.

World time advances only inside actuator calls: ``move`` / ``wait_ticks`` / ``attack`` /
``use`` for their tick counts, and ``SimConfig.action_ticks`` for discrete inputs (look,
slot select, GUI clicks ...). The world is frozen between calls and while paused.

While paused (``Body.pause`` / PauseController) every input that would act on the world
(look, keys, move, attack, use, hotbar, drop, inventory and GUI input, close_screen and
``wait_ticks``) fails with ``sim.paused`` and performs nothing, whichever way the pause
was entered; only ``Body.resume`` unpauses. Pause-menu widgets and F3 chords still work.

The TRAINING tick freeze (:class:`SimTickFreezer`, the model of ``rsg.live.operator.TickFreezePauser``)
opens no menu: perception keeps reading the game view. Body input still fails while it holds (the
client handles keys in its tick; the core body refuses a look on a paused world); a camera turn goes
through the quick-view port (:class:`SimQuickViews`, the practice mod's exact turn on the render
thread), which applies at once and costs no tick.

Ground truth (``SimTruth``) goes to ``truth_sink`` when given (an evaluator's sink that
bus subscribers never see) and to the shared bus only if ``SimConfig.publish_truth``.
"""

import logging
from typing import Any, Callable

from rsg.core.body import KeyState, LookMode, MouseButton, PrimitiveResult
from rsg.core.clock import GameClock, PauseVariant
from rsg.core.events import EventSink
from rsg.core.input_policy import Chord
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter

from .reasons import SimTruth
from .world import SimWorld

__all__ = ["SimActuator", "SimQuickViews", "SimTickFreezer", "SimTickSource", "TICK_FREEZE", "align_clock"]

TICK_FREEZE = "tick_freeze"
"""``SimWorld.pause_variant`` (and the pause actuator's ``variant_label``) of the TRAINING tick freeze."""

log = logging.getLogger(__name__)

_TRUTH_KINDS = frozenset(
    {
        "player_died",
        "player_respawned",
        "dimension_change",
        "portal_lit",
        "end_portal_activated",
        "spawn_set",
        "slept",
        "dragon_perched",
        "dragon_takeoff",
        "dragon_killed",
        "credits",
        "crystal_destroyed",
        "piglin_angered",
        "barter",
        "item_destroyed",
        "item_despawned",
        "eye_thrown",
        "eye_finished",
        "mob_killed",
        "explosion",
        "bed_exploded",
        "fluid_mix",
    }
)


class SimTickSource:
    """Exact tick counter for :class:`~rsg.core.clock.GameClock` (reads ``SimWorld.tick``).

    May be created before the world exists (``SimTickSource()``) and bound later, so the
    runner can build the clock first.
    """

    def __init__(self, world: SimWorld | None = None) -> None:
        self.world = world

    def bind(self, world: SimWorld) -> None:
        self.world = world

    def current_tick(self) -> int | None:
        return None if self.world is None else self.world.tick


def align_clock(clock: GameClock, world: SimWorld) -> bool:
    """Make a started GameClock agree with the world's day time and nominal IGT.

    Workaround for core change request CR-2 (``docs/modules/body_sim.md``): GameClock has
    no public API to start at a non-zero day time or IGT, which scenario worlds need
    (``dusk_on_surface`` starts at day time 12,000). Touches the clock's private fields
    only when they exist; returns False (and changes nothing) otherwise.
    """
    if not clock.started:
        return False
    if getattr(clock, "_rsg_sim_aligned", False):
        return True
    try:
        if world.igt_offset_ticks and getattr(clock, "_start_tick", None) is not None:
            clock._start_tick -= int(world.igt_offset_ticks)  # type: ignore[attr-defined]
        igt = clock.igt_ticks()
        clock._day_time_at_reset = int(world.day_time)  # type: ignore[attr-defined]
        clock._day_reset_tick = igt  # type: ignore[attr-defined]
        clock._rsg_sim_aligned = True  # type: ignore[attr-defined]
    except AttributeError:  # pragma: no cover - core changed shape
        log.warning("GameClock internals changed; SimBody cannot align the day-time estimate")
        return False
    return True


class SimActuator(PrivilegedAdapter):
    REQUIRED_CHANNELS = (Channel.SIM_STATE,)

    def __init__(
        self,
        *tokens: CapabilityToken,
        world: SimWorld,
        clock: GameClock | None = None,
        publish: Callable[[Any], Any] | None = None,
        truth_sink: EventSink | None = None,
    ) -> None:
        super().__init__(*tokens)
        self.world = world
        self.clock = clock
        self._publish = publish
        self._truth_sink = truth_sink
        self._aligned = False
        self._truth_cursor = 0
        if clock is not None:
            world.on_slept.append(self._slept)

    # -- bookkeeping ------------------------------------------------------------------------------------------------
    def _slept(self) -> None:
        if self.clock is not None and self.clock.started:
            self.clock.on_slept()

    def _pre(self) -> None:
        if not self._aligned and self.clock is not None and self.clock.started:
            self._aligned = align_clock(self.clock, self.world)

    def _post(self) -> None:
        to_bus = self._publish is not None and self.world.config.publish_truth
        if self._truth_sink is None and not to_bus:
            self._truth_cursor = len(self.world.truth)
            return
        evs = self.world.truth[self._truth_cursor :]
        self._truth_cursor = len(self.world.truth)
        for ev in evs:
            if ev.kind not in _TRUTH_KINDS:
                continue
            truth = SimTruth(what=ev.kind, tick=ev.tick, data=_jsonable(ev.data))
            try:
                if self._truth_sink is not None:
                    self._truth_sink.write(truth)
                if to_bus:
                    assert self._publish is not None
                    self._publish(truth)
            except Exception:  # noqa: BLE001 - logging must not break the body
                log.exception("could not deliver sim truth event")

    def _advance(self, ticks: int) -> int:
        n = self.world.run(ticks, stop_on_death=False)
        return n

    def _discrete(self, name: str) -> int:
        return self._advance(int(self.world.config.action_ticks.get(name, 0)))

    def _ok(self, ticks: int, **detail: Any) -> PrimitiveResult:
        self._post()
        return PrimitiveResult.success(ticks_elapsed=ticks, detail=detail if self.world.config.report_effects else {})

    def _fail(self, reason: str, ticks: int = 0) -> PrimitiveResult:
        self._post()
        return PrimitiveResult.failure(reason, ticks_elapsed=ticks)

    def _alive(self) -> bool:
        return self.world.player.alive

    def _blocked(self) -> PrimitiveResult | None:
        """The failure for a world input that cannot be performed now (paused / dead)."""
        if self.world.paused:
            return self._fail("sim.paused")
        if not self._alive():
            return self._fail("sim.player_dead")
        return None

    # -- Actuator protocol -------------------------------------------------------------------------------------------
    async def start(self) -> None:
        self._pre()

    async def stop(self) -> None:
        self.world.action_release_all()

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        self.world.action_look(yaw_deg, pitch_deg, mode)
        return self._ok(self._discrete("look"), yaw=self.world.player.yaw, pitch=self.world.player.pitch)

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult:
        return self._fail("sim.unsupported")

    async def set_keys(self, keys: KeyState) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        self.world.action_set_keys(keys)
        return self._ok(0)

    async def move(self, keys: KeyState, ticks: int) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        p = self.world.player
        saved = p.keys.model_copy(update={"attack": p.attack_held, "use": p.use_held})
        self.world.action_set_keys(keys)
        n = self._advance(ticks)
        if p.alive:
            self.world.action_set_keys(saved)
        else:
            self.world.action_release_all()
        return self._ok(n, pos=p.pos)

    async def attack(self, hold_ticks: int) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        w = self.world
        before = len(w.truth)
        w.press_attack()
        n = self._advance(max(1, hold_ticks))
        w.release_attack()
        return self._ok(n, events=[e.kind for e in w.truth[before:]])

    async def use(self, hold_ticks: int) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        w = self.world
        before = len(w.truth)
        w.press_use()
        n = self._advance(max(1, hold_ticks))
        if w.player.alive:
            w.release_use()
        return self._ok(n, events=[e.kind for e in w.truth[before:]])

    async def select_slot(self, slot: int) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        self.world.action_select_slot(slot)
        return self._ok(self._discrete("select_slot"))

    async def pick_block(self) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        self.world.action_pick_block()
        return self._ok(self._discrete("pick_block"))

    async def drop(self, stack: bool) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        self.world.action_drop(stack)
        return self._ok(self._discrete("drop"))

    async def swap_offhand(self) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        self.world.action_swap_offhand()
        return self._ok(self._discrete("swap_offhand"))

    async def open_inventory(self) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        self.world.action_open_inventory()
        return self._ok(self._discrete("open_inventory"))

    async def close_screen(self) -> PrimitiveResult:
        self._pre()
        if self.world.paused:
            return self._fail("sim.paused")  # Esc would resume behind the PauseController's back
        self.world.action_close_screen()
        return self._ok(self._discrete("close_screen") if self._alive() else 0)

    async def gui_click(self, slot_id: int, button: MouseButton, shift: bool) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        err = self.world.action_gui_click(slot_id, button is MouseButton.RIGHT, shift)
        if err:
            return self._fail(err)
        return self._ok(self._discrete("gui_click"))

    async def click_widget(self, widget_id: str) -> PrimitiveResult:
        self._pre()
        err = self.world.action_click_widget(widget_id)
        if err:
            return self._fail(err)
        ticks = self._discrete("click_widget") if self._alive() and not self.world.paused else 0
        return self._ok(ticks)

    async def recipe_book_craft(self, item_id: str, count: int) -> PrimitiveResult:
        self._pre()
        if (bad := self._blocked()) is not None:
            return bad
        err = self.world.action_recipe_book_craft(item_id, count)
        if err:
            return self._fail(err)
        return self._ok(self._discrete("recipe_book_craft"))

    async def press_chord(self, chord: Chord) -> PrimitiveResult:
        self._pre()
        err = self.world.action_press_chord(chord)
        if err:
            return self._fail(err)
        return self._ok(self._discrete("press_chord") if self._alive() else 0)

    async def release_all(self) -> PrimitiveResult:
        self.world.action_release_all()  # releasing held inputs is always safe, even paused
        return PrimitiveResult.success(ticks_elapsed=0)

    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        w = self.world
        w.action_close_screen()
        w.action_release_all()
        if not w.paused:
            # opening the pause costs real time; subtitle entries keep ageing meanwhile
            w.advance_wall(int(w.rules.sound.get("pause_wall_ticks", 0)))
        w.paused = True
        w.pause_variant = variant.value
        return PrimitiveResult.success(ticks_elapsed=0)

    async def resume(self) -> PrimitiveResult:
        w = self.world
        w.paused = False
        w.pause_variant = None
        return PrimitiveResult.success(ticks_elapsed=0)

    async def wait_ticks(self, ticks: int) -> PrimitiveResult:
        self._pre()
        if self.world.paused:
            return self._fail("sim.paused")
        return self._ok(self._advance(ticks))

    async def query_paused(self) -> bool | None:
        return self.world.paused


class SimTickFreezer:
    """The TRAINING think-pause actuator over a SimWorld: the model of
    :class:`rsg.live.operator.TickFreezePauser` (``tick.freeze`` / ``tick.unfreeze`` through the practice
    mod's oracle). Pausing releases every key and freezes the world (``pause_variant`` ``tick_freeze``):
    no menu opens, F3, the HUD and the screen keep reading the game view, camera turns still apply
    (:meth:`SimActuator.look`), and no tick runs until :meth:`resume`. Confirmation is the world's own
    flag (the live pauser asks the mod's ``tick.status``). Install it as the PauseController's actuator
    (``SimHarness.create(think_pause="tick_freeze")``)."""

    variant_label = TICK_FREEZE

    def __init__(self, world: SimWorld) -> None:
        self.world = world
        self.pauses = 0
        self.resumes = 0

    async def pause(self, variant: Any = None) -> PrimitiveResult:  # noqa: ARG002 - every variant freezes
        w = self.world
        w.action_release_all()
        if not w.paused:
            self.pauses += 1
        w.paused = True
        w.pause_variant = TICK_FREEZE
        return PrimitiveResult.success(ticks_elapsed=0, detail={"variant": TICK_FREEZE})

    async def resume(self) -> PrimitiveResult:
        w = self.world
        if w.paused:
            self.resumes += 1
        w.paused = False
        w.pause_variant = None
        return PrimitiveResult.success(ticks_elapsed=0, detail={"variant": TICK_FREEZE})

    async def confirm_paused(self) -> bool:
        return self.world.paused and self.world.pause_variant == TICK_FREEZE

    async def confirm_running(self) -> bool:
        return not self.world.paused


class SimQuickViews:
    """The quick-view port over a SimBody: the model of :class:`rsg.bodies.pixel.sweep.ModQuickViews`
    (practice-mod input and frames), installed as ``ctx.extras["quick_views"]`` by
    ``SimHarness.create(think_pause="tick_freeze")``. :meth:`turn` applies a relative turn at once,
    frozen or not, and costs no tick (the mod's exact turn, applied on the render thread);
    :meth:`view` is a turn plus a capture (the observation stands in for the frame) and :meth:`read`
    returns that observation. ``freeze_ok`` is the flag the motor clears when frozen turns never show."""

    def __init__(self, world: SimWorld, body: Any) -> None:
        self.world = world
        self.body = body
        self.freeze_ok = True
        self.turns = 0
        self.views = 0

    async def turn(self, dyaw: float, dpitch: float) -> float:
        if self.world.player.alive:
            self.world.action_look(float(dyaw), float(dpitch), LookMode.REL)
        self.turns += 1
        return 0.0

    async def view(self, dyaw: float, dpitch: float) -> Any:
        await self.turn(dyaw, dpitch)
        self.views += 1
        return await self.body.capture()

    async def read(self, frame: Any, channels: Any) -> Any:  # noqa: ARG002 - the stored observation has every channel
        return frame


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)
