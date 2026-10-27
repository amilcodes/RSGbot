"""PixelBody end to end over the toy client: capture with the real F3 / screen readers, pauses
confirmed from pixels, aiming, GUI clicks, the input policy, focus loss and exceptions."""

import pytest

from rsg.core.body import KeyState, LookMode, MouseButton
from rsg.core.clock import PauseController, PauseReason, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import ContractViolation, InputDenied, NotConfigured, RulesetViolation, Unavailable, WorldPausedError
from rsg.core.events import PauseEnded, PauseStarted
from rsg.core.input_policy import Chord
from rsg.core.knowledge import FactBase, ValidationResult
from rsg.core.latency import Layer
from rsg.core.observation import ObsChannel, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.registry import body_factory
from rsg.core.ruleset import CalculatorMode, ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.testing import ScriptedSource
from rsg.core.units import Facing, wrap_degrees
from rsg.bodies import pixel as pixel_mod
from rsg.bodies.pixel import build_pixel_body, pause_variants_for
from rsg.bodies.pixel.events import UnexpectedPause
from rsg.bodies.pixel.testing import FakeClient, shared_kit
from rsg.perception.detector.camera import CameraModel
from rsg.perception.vision.hints import META_FACING, META_FOV
from rsg.shell.events import InputAborted
from rsg.shell.fakes import CallableGrabber, ManualHotkeyListener, StaticFocusProbe, StaticWindowLister, game_window


def test_registry_resolves_the_pixel_factory():
    assert body_factory("pixel", Ruleset.ruleset_run()) is build_pixel_body


@pytest.mark.parametrize("mode,role", [(RunMode.OFFLINE_SIM, ProcessRole.AGENT), (RunMode.REHEARSAL, ProcessRole.AGENT)])
def test_build_refuses_modes_without_a_pixel_body(mode, role):
    from rsg.core.clock import GameClock
    from rsg.core.events import EventBus

    with pytest.raises(RulesetViolation):
        build_pixel_body(Settings(), Ruleset.for_mode(mode, role), GameClock(), EventBus())


def test_build_fails_closed_without_os_access_and_without_the_jar(monkeypatch):
    from rsg.core.clock import GameClock
    from rsg.core.events import EventBus

    def no_permissions() -> None:
        raise NotConfigured("shell.os_permissions", "grant Screen Recording")

    monkeypatch.setattr(pixel_mod, "require_os_permissions", no_permissions)
    with pytest.raises(NotConfigured):
        build_pixel_body(Settings(), Ruleset.ruleset_run(), GameClock(), EventBus())
    # OS parts injected, perception from settings: no client jar -> NotConfigured, never a blind body
    cl = FakeClient(shared_kit())
    gw = game_window()
    probe = StaticFocusProbe()
    probe.focus(gw)
    with pytest.raises(NotConfigured):
        build_pixel_body(
            Settings(), Ruleset.ruleset_run(), GameClock(), EventBus(), backend=cl.backend, lister=StaticWindowLister([gw]),
            focus_probe=probe, grabber=CallableGrabber(cl.render), hotkey_listener=ManualHotkeyListener(), machine_id="m",
        )


async def test_sources_must_carry_pixel_provenance(make_rig):
    with pytest.raises(ContractViolation):
        await make_rig(sources=[ScriptedSource(ObsChannel.HUD, Provenance.SIM)])


async def test_capabilities_follow_the_ruleset(make_rig):
    r = await make_rig(start=False)
    caps = r.body.capabilities
    assert caps.has_frames and caps.aim_at_screen and caps.real_cursor_gui and caps.can_pause
    assert not caps.exact_ticks and not caps.sync_stepping
    assert caps.pause_variants == {PauseVariant.ESC_MENU}  # V20 untested
    assert Chord.F3_B in caps.chords and Chord.SHIFT_F3 in caps.chords
    for c in (Chord.CHAT_OPEN, Chord.COMMAND_OPEN, Chord.F3_C, Chord.F3_N, Chord.ESC, Chord.F3_ESC, Chord.F1):
        assert c not in caps.chords
    assert caps.channels == {ObsChannel.F3, ObsChannel.SCREEN}
    rt = await make_rig(start=False, ruleset=Ruleset.ruleset_run(TimingTier.REALTIME))
    assert not rt.body.capabilities.can_pause and rt.body.capabilities.pause_variants == frozenset()
    f3c = await make_rig(start=False, ruleset=Ruleset.ruleset_run(calculator_mode=CalculatorMode.F3C_CLIPBOARD))
    assert Chord.F3_C in f3c.body.capabilities.chords
    val = await make_rig(start=False, ruleset=Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR))
    assert PauseVariant.F3_ESC in val.body.capabilities.pause_variants


def test_f3esc_joins_the_variants_once_v20_is_validated():
    core = FactBase.load_core()
    overlay = ValidationResult(fact_id="validation.pause_frame_f3esc", validation_id="V20", status="validated", measured_value=True, evidence_refs=("runs/v20.jsonl",), date="2026-10-01", scenario="v20_pause_frame")
    validated = FactBase([core.get(i) for i in core.ids()], [overlay])
    rs = Ruleset.ruleset_run()
    assert pause_variants_for(rs, core) == {PauseVariant.ESC_MENU}
    assert pause_variants_for(rs, validated) == {PauseVariant.ESC_MENU, PauseVariant.F3_ESC}


async def test_capture_reads_f3_and_screen_and_feeds_the_next_frame(make_rig):
    r = await make_rig()
    r.client.yaw, r.client.pitch = -33.3, 12.5
    obs = await r.body.capture()
    f3 = obs.f3.value_or_none()
    assert f3 is not None and f3.facing == Facing(-33.3, 12.5) and f3.xyz == r.client.position
    assert obs.screen.value.screen is ScreenType.IN_GAME and obs.body_kind == "pixel"
    assert r.body.view.facing == Facing(-33.3, 12.5)
    nxt = await r.body.capture_source.grab()
    assert nxt.frame_id == obs.frame_id + 1
    assert nxt.meta[META_FOV] == 110.0 and nxt.meta[META_FACING] == Facing(-33.3, 12.5)
    assert r.latency.summary()[Layer.SHELL_CAPTURE.value]["n"] >= 2


async def test_pause_self_test_with_the_esc_menu(make_rig):
    r = await make_rig()
    pc = r.pause_controller()
    res = await pc.self_test()
    assert res["ok"] and res["variant"] == "esc_menu"
    assert r.client.screen == "in_game"
    assert [x for x in r.client.log if x.startswith("escape")] == ["escape -> pause_menu", "escape -> in_game"]
    assert r.sink.of(PauseStarted) and r.sink.of(PauseEnded)
    assert pc.accountant.records[-1].reason is PauseReason.SELF_TEST
    assert r.client.f3  # pausing never toggled the debug overlay


async def test_pause_confirmation_requires_a_frozen_world(make_rig):
    r = await make_rig()
    pc = r.pause_controller()
    async with pc.think(PauseReason.THINK_STRATEGIST):
        chk = r.body.last_pause_check
        assert chk is not None and chk.confirmed and chk.freeze is not None and chk.freeze.frozen
        assert r.clock.paused
    assert not r.clock.paused
    lan = await make_rig(client=FakeClient(shared_kit(), freeze_on_pause=False))
    pc2 = lan.pause_controller()
    with pytest.raises(Unavailable):
        await pc2.pause(PauseReason.ALARM)  # the menu is up but the world keeps moving
    assert "moves" in lan.body.last_pause_check.reason
    assert not lan.clock.paused


async def test_f3esc_pause_in_validation_mode(make_rig):
    r = await make_rig(ruleset=Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR))
    pc = r.pause_controller(preferred_variant=PauseVariant.F3_ESC, pause_frame_validated=True)
    res = await pc.self_test()
    assert res["ok"] and res["variant"] == "f3_esc"
    assert "escape -> pause_f3esc" in r.client.log
    assert r.client.f3  # F3 was part of a combo: no overlay toggle


async def test_world_time_primitives_are_refused_while_paused(make_rig):
    r = await make_rig()
    pc = r.pause_controller()
    await pc.pause(PauseReason.THINK_ARBITER)
    with pytest.raises(WorldPausedError):
        await r.body.look(10.0, 0.0, LookMode.REL)
    with pytest.raises(WorldPausedError):
        await r.body.set_keys(KeyState(forward=True))
    assert (await r.body.release_all()).ok
    await pc.resume()
    assert r.client.screen == "in_game"


async def test_look_absolute_with_f3_feedback_and_relative(make_rig):
    r = await make_rig()
    res = await r.body.look(90.0, -20.0, LookMode.ABS)
    assert res.ok and res.detail["verified"]
    assert abs(wrap_degrees(r.client.yaw - 90.0)) <= 0.15 and abs(r.client.pitch + 20.0) <= 0.15
    res = await r.body.look(-175.0, 0.0, LookMode.ABS)  # the short way across +-180
    assert res.ok and abs(wrap_degrees(r.client.yaw + 175.0)) <= 0.15
    y0 = r.client.yaw
    res = await r.body.look(15.0, 0.0, LookMode.REL)
    assert res.ok and abs(wrap_degrees(r.client.yaw - (y0 + 15.0))) <= 0.1


async def test_look_corrects_a_miscalibrated_gain(make_rig):
    from rsg.bodies.pixel.testing import gain_for

    r = await make_rig(aim_gain=gain_for(0.17))  # the client really turns 0.15 deg per count
    res = await r.body.look(60.0, 10.0, LookMode.ABS)
    assert res.ok and res.detail["corrections"] >= 1
    assert abs(wrap_degrees(r.client.yaw - 60.0)) <= 0.15


async def test_aim_at_screen_brings_the_pixel_under_the_crosshair(make_rig):
    r = await make_rig()
    r.client.yaw, r.client.pitch = 20.0, 10.0
    await r.body.capture()
    u, v = 1000.0, 250.0
    ray = CameraModel(1280, 720, 110.0).ray(u, v, Facing(20.0, 10.0))  # the profile default FOV (Quake Pro)
    res = await r.body.aim_at_screen(u, v)
    assert res.ok and not res.detail["assumed_level"]
    d = r.client.facing.direction()
    assert d.x == pytest.approx(ray[0], abs=3e-3) and d.y == pytest.approx(ray[1], abs=3e-3) and d.z == pytest.approx(ray[2], abs=3e-3)
    out = await r.body.aim_at_screen(5000.0, 10.0)
    assert not out.ok and out.reason == "pixel.out_of_frame"


async def test_looking_needs_a_calibrated_gain(make_rig):
    r = await make_rig(aim_gain=None)
    with pytest.raises(NotConfigured):
        await r.body.look(10.0, 0.0, LookMode.REL)


async def test_the_camera_does_not_turn_with_a_screen_open(make_rig):
    r = await make_rig()
    assert (await r.body.open_inventory()).ok and r.client.screen == "inventory"
    y0 = r.client.yaw
    res = await r.body.look(30.0, 0.0, LookMode.REL)
    assert not res.ok and res.reason == "pixel.not_in_game" and r.client.yaw == y0
    res = await r.body.set_keys(KeyState(forward=True))
    assert not res.ok and r.body.controller.held == frozenset()
    assert (await r.body.close_screen()).ok and r.client.screen == "in_game"
    assert (await r.body.close_screen()).detail == {"already": "in_game"}


async def test_sneak_mode_pins_the_crouch_through_the_leased_body_and_screen_clicks_are_not_shift_clicks(make_rig):
    """Live 2026-10-15: the leased body (what skills hold) had no hold_sneak, so sneak mode fell back to per-action holds
    that the motor let go of between aim steps. Through the real chain the crouch stays down across looks, uses, moves
    and the release between actions; a click in a screen lets go of it first (a held shift makes every click a
    shift-click) and the next batch presses it again."""
    from rsg.core.bodylock import BodyLock, Priority

    r = await make_rig()
    b = (await BodyLock(r.body).acquire("skill:t", Priority.SKILL)).body
    assert (await b.hold_sneak(True)).ok and "left.shift" in r.client.keys_down
    await b.look(10.0, 0.0, LookMode.REL)
    await b.use(1)
    await b.move(KeyState(forward=True), 2)
    await b.release_all()
    assert "left.shift" in r.client.keys_down
    assert (await b.open_inventory()).ok
    st = (await r.body.capture()).screen.value
    slot = next(int(k.split(".")[1]) for k in st.widgets if k.startswith("slot."))
    r.client.backend.clear()
    assert (await b.gui_click(slot, MouseButton.LEFT, False)).ok
    ev = r.client.backend.events
    up = next(i for i, e in enumerate(ev) if e[0] == "key_up" and e[1][0] == "left.shift")
    assert up < next(i for i, e in enumerate(ev) if e[0] == "mouse_down") and "left.shift" not in r.client.keys_down
    assert (await b.close_screen()).ok
    assert "left.shift" in r.client.keys_down  # pressed again by the next batch
    assert (await b.hold_sneak(False)).ok and "left.shift" not in r.client.keys_down


async def test_gui_click_goes_through_screenstate_geometry(make_rig):
    r = await make_rig()
    await r.body.open_inventory()
    obs = await r.body.capture()
    st = obs.screen.value
    slot = next(int(k.split(".")[1]) for k in st.widgets if k.startswith("slot."))
    rect = st.widgets[f"slot.{slot}"]
    r.client.backend.clear()
    res = await r.body.gui_click(slot, MouseButton.LEFT, shift=True)
    assert res.ok
    cx, cy = rect.x + rect.w / 2, rect.y + rect.h / 2
    geo = r.body.window.geometry()
    moves = [e[1] for e in r.client.backend.events if e[0] == "move_to"]
    assert moves[0] == geo.frame_to_screen(cx, cy)  # the click lands on the slot's centre
    assert r.client.backend.kinds() == ["move_to", "key_down", "mouse_down", "mouse_up", "key_up", "move_to"]  # shift-click, then park
    n = st.widgets["screen.neutral"]
    park = (n.x + n.w / 2, n.y + n.h / 2)
    assert r.client.cursor_pt == geo.frame_to_screen(*park)  # parked off the slots: no tooltip on the next read
    meta = (await r.body.capture_source.grab()).meta
    assert meta["cursor_px"] == park
    bad = await r.body.gui_click(999, MouseButton.LEFT, False)
    assert not bad.ok and bad.reason == "pixel.widget_not_visible"
    await r.body.close_screen()
    res = await r.body.gui_click(slot, MouseButton.LEFT, False)
    assert not res.ok  # no container on screen


async def test_save_and_quit_back_to_game_and_unknown_widgets_are_refused(make_rig):
    r = await make_rig()
    pc = r.pause_controller()
    await pc.pause(PauseReason.OPERATOR)
    r.client.backend.clear()
    with pytest.raises(InputDenied):
        await r.body.click_widget("pause_menu.save_and_quit")
    with pytest.raises(InputDenied):
        await r.body.click_widget("pause_menu.mystery_button")
    with pytest.raises(InputDenied):
        await r.body.click_widget("pause_menu.back_to_game")  # would resume behind the PauseController's back
    assert "mouse_down" not in r.client.backend.kinds()
    assert r.client.screen == "pause_menu" and r.clock.paused
    await pc.resume()
    assert r.client.screen == "in_game" and not r.clock.paused


async def test_chord_denylist(make_rig):
    r = await make_rig()
    for chord in (Chord.CHAT_OPEN, Chord.COMMAND_OPEN, Chord.F3_C, Chord.F3_N, Chord.F1, Chord.F11):
        with pytest.raises(InputDenied):
            await r.body.press_chord(chord)
    for chord in (Chord.ESC, Chord.F3_ESC):
        with pytest.raises(InputDenied):
            await r.body.press_chord(chord)
        with pytest.raises(InputDenied):
            await r.body.actuator.press_chord(chord)  # the actuator refuses on its own too
    assert r.client.backend.pressed() == []
    assert r.client.screen == "in_game"
    res = await r.body.press_chord(Chord.F3_B)
    assert res.ok and r.client.backend.pressed() == ["f3", "b"] and r.client.f3


async def test_f3c_chord_allowed_when_declared(make_rig):
    r = await make_rig(ruleset=Ruleset.ruleset_run(calculator_mode=CalculatorMode.F3C_CLIPBOARD))
    assert (await r.body.press_chord(Chord.F3_C)).ok
    assert r.client.backend.pressed() == ["f3", "c"]


async def test_focus_loss_aborts_and_releases(make_rig):
    r = await make_rig()
    assert (await r.body.set_keys(KeyState(forward=True, sprint=True))).ok
    assert r.client.backend.down == {"w", "left.control"}
    r.focus.blur()
    res = await r.body.move(KeyState(forward=True), 4)
    assert not res.ok and res.reason == "pixel.focus_lost"
    assert r.body.controller.held == frozenset() and r.client.backend.down == set()
    assert r.sink.of(InputAborted)


async def test_exceptions_release_keys(make_rig):
    r = await make_rig()
    await r.body.set_keys(KeyState(forward=True))
    r.client.backend.fail_on = {"mouse_down"}
    with pytest.raises(RuntimeError):
        await r.body.attack(5)
    assert r.body.controller.held == frozenset() and "w" not in r.client.backend.down


async def test_movement_and_item_keys(make_rig):
    r = await make_rig()
    assert (await r.body.set_keys(KeyState(forward=True, sneak=True, attack=True))).ok
    assert r.body.controller.held == {"w", "left.shift", "mouse.left"}
    assert r.body.view.sneaking() is True
    assert (await r.body.set_keys(KeyState())).ok and r.body.controller.held == frozenset()
    res = await r.body.move(KeyState(back=True, jump=True), 2)
    assert res.ok and res.ticks_elapsed is not None and res.ticks_elapsed >= 2
    assert "s" in r.client.backend.pressed() and r.client.backend.down == set()
    assert (await r.body.select_slot(3)).ok and r.client.hotbar_slot == 3
    assert (await r.body.swap_offhand()).ok and r.client.backend.pressed()[-1] == "f"
    assert (await r.body.drop(False)).ok and r.client.backend.pressed()[-1] == "q"
    r.body.actuator.macos = True
    res = await r.body.drop(True)
    assert not res.ok and res.reason == "pixel.drop_stack_unsafe"
    long = await r.body.move(KeyState(forward=True), 20 * 60)
    assert not long.ok and long.reason == "pixel.hold_limit"
    assert (await r.body.use(1)).ok and (await r.body.wait_ticks(1)).ok


async def test_unrequested_pause_is_reported(make_rig):
    r = await make_rig()
    r.client.screen = "pause_menu"  # the client auto-paused (focus left the window)
    await r.body.capture()
    await r.body.capture()
    ev = r.sink.of(UnexpectedPause)
    assert len(ev) == 1 and ev[0].screen == "pause_menu"


async def test_resume_and_pause_refuse_from_wrong_screens(make_rig):
    r = await make_rig()
    res = await r.body.resume()
    assert res.ok and res.detail == {"already": "in_game"}
    r.client.screen = "title"
    assert (await r.body.actuator.pause(PauseVariant.ESC_MENU)).reason == "pixel.cannot_pause"
    assert (await r.body.actuator.resume()).reason == "pixel.not_paused"


async def test_pause_from_the_inventory_closes_it_first(make_rig):
    r = await make_rig()
    await r.body.open_inventory()
    pc = r.pause_controller()
    await pc.pause(PauseReason.ALARM)
    assert r.client.screen == "pause_menu" and r.clock.paused
    await pc.resume()
    assert r.client.screen == "in_game"


async def test_recipe_book_craft_clicks_the_recipe_button(make_rig):
    r = await make_rig(client=FakeClient(shared_kit(), recipes=[("iron_pickaxe", True, False), ("bucket", False, False)]))
    res = await r.body.recipe_book_craft("minecraft:iron_pickaxe", 1)
    assert not res.ok  # in game: no recipe book on screen
    await r.body.open_inventory()
    obs = await r.body.capture()
    st = obs.screen.value
    assert st.recipe_book_open and "recipe_book.recipe.iron_pickaxe" in st.widgets
    rect = st.widgets["recipe_book.recipe.iron_pickaxe"]
    out = st.widgets["slot.0"]
    geo = r.body.window.geometry()
    recipe_pt = geo.frame_to_screen(rect.x + rect.w / 2, rect.y + rect.h / 2)
    out_pt = geo.frame_to_screen(out.x + out.w / 2, out.y + out.h / 2)
    # nothing appears in the output (no ingredients): one recipe click, nothing taken
    r.client.backend.clear()
    res = await r.body.recipe_book_craft("minecraft:iron_pickaxe", 2)
    assert res.ok and res.detail["clicks"] == 1 and res.detail["taken"] == 0, res.detail
    assert out_pt not in [e[1] for e in r.client.backend.events if e[0] == "move_to"]
    # the output shows one pickaxe per recipe click: 2 items = 2 x (recipe click, shift-click output)
    r.client.contents = {0: ("iron_pickaxe", 1)}
    r.body.view.screen_wall = None
    r.client.backend.clear()
    res = await r.body.recipe_book_craft("minecraft:iron_pickaxe", 2)
    assert res.ok and res.detail["clicks"] == 2 and res.detail["taken"] == 2 and res.detail["made_seen"] == 2, res.detail
    moves = [e[1] for e in r.client.backend.events if e[0] == "move_to"]
    assert [m for m in moves if m in (recipe_pt, out_pt)] == [recipe_pt, out_pt, recipe_pt, out_pt]
    n = st.widgets["screen.neutral"]
    park_pt = geo.frame_to_screen(n.x + n.w / 2, n.y + n.h / 2)
    # parked after every recipe click (its tooltip hid the table's output slot) and every take
    assert moves.index(park_pt) == moves.index(recipe_pt) + 1
    kinds = r.client.backend.kinds()
    assert kinds.count("mouse_down") == 4 and kinds.count("key_down") == 2  # shift only on the output clicks, never craft-all
    # a 4-item batch: 4 wanted = ONE craft (live 2026-10-06: one click per item made 16 sticks)
    r.client.contents = {0: ("stick", 4)}
    r.body.view.screen_wall = None
    r.client.backend.clear()
    res = await r.body.recipe_book_craft("minecraft:iron_pickaxe", 4)
    assert res.ok and res.detail["clicks"] == 1 and res.detail["taken"] == 1 and res.detail["made_seen"] == 4, res.detail
    r.client.contents = {}
    missing = await r.body.recipe_book_craft("minecraft:shield", 1)
    assert not missing.ok and missing.reason == "pixel.widget_not_visible"
    r.client.recipes = None
    r.body.view.screen_wall = None
    closed = await r.body.recipe_book_craft("minecraft:iron_pickaxe", 1)
    assert not closed.ok and closed.reason == "pixel.recipe_book_closed"


async def test_a_moved_window_is_adopted_a_closed_one_blinds_the_body(make_rig):
    from rsg.core.observation import ReadingStatus
    from rsg.shell.window import WindowInfo

    r = await make_rig()
    await r.body.set_keys(KeyState(forward=True))
    w = r.window
    moved = WindowInfo(w.window_id, w.owner_pid, w.owner_name, w.title, (300.0, 120.0, *w.bounds_pt[2:]), w.scale)
    r.lister.windows = [moved]
    r.focus.focus(moved)
    r.body.capture_source._count = 0  # force the periodic re-verification on the next grab
    obs = await r.body.capture()
    assert obs.f3.known and r.body.last_frame.meta.get("shell.relocated") is True
    assert r.body.window.geometry().content_pt[0] == 300.0  # clicks now map into the moved window
    r.lister.windows = []  # the client closed
    r.body.capture_source._count = 0
    obs = await r.body.capture()
    assert obs.frame_id is None
    assert all(rd.status is ReadingStatus.UNAVAILABLE for rd in obs.readings.values())
    assert r.body.controller.held == frozenset()  # nothing stays pressed while blind


async def test_capture_right_after_a_turn_waits_until_the_turn_rendered(make_rig):
    """Regression (live run 2026-10-06): the first capture after a mouse move grabbed pixels
    ~10 ms later and read the PRE-turn F3 facing; motor.look_to then 'converged' on stale reads.
    capture() and observe() must not grab before turned_wall + turn_latency_s."""
    import dataclasses
    import time

    from rsg.bodies.pixel.testing import FAST_TUNING

    r = await make_rig(tuning=dataclasses.replace(FAST_TUNING, turn_settle_s=0.08))
    grabs: list[float] = []
    grabber = r.body.capture_source.grabber
    orig = grabber.grab

    def grab(region):
        grabs.append(time.monotonic())
        return orig(region)

    grabber.grab = grab
    await r.body.capture()
    assert (await r.body.look(15.0, 0.0, LookMode.REL)).ok
    turned = r.body.view.turned_wall
    assert turned is not None
    grabs.clear()
    await r.body.capture()
    assert grabs and grabs[0] >= turned + 0.08 - 1e-3
    grabs.clear()
    await r.body.observe()
    assert grabs and grabs[0] >= turned + 0.08 - 1e-3
    # long after the turn: no extra wait
    t0 = time.monotonic()
    await r.body.capture()
    assert time.monotonic() - t0 < 0.08


async def test_first_turn_after_a_cursor_relock_is_primed(make_rig):
    """Regression (live run 2026-10-06): 1.16.1 swallows the first motion event after it re-locks
    the cursor (resume from the Esc menu, closing a screen, session start). The actuator sends a
    +1/-1 primer pair before the first turn after such a change, and only then."""
    r = await make_rig()
    moves: list[tuple[int, int]] = []
    backend = r.body.controller.backend
    orig = backend.move_relative

    def rec(dx, dy):
        moves.append((dx, dy))
        return orig(dx, dy)

    backend.move_relative = rec
    await r.body.capture()
    assert (await r.body.look(15.0, 0.0, LookMode.REL)).ok
    assert moves[:2] == [(1, 0), (-1, 0)] and moves[2][0] == 100
    moves.clear()
    assert (await r.body.look(15.0, 0.0, LookMode.REL)).ok
    assert moves == [(100, 0)]  # no primer while the cursor stays locked
    moves.clear()
    pc = PauseController(r.ruleset, r.clock, r.body)
    await pc.pause(PauseReason.AIM_CHECK)
    await pc.resume()
    assert (await r.body.look(-15.0, 0.0, LookMode.REL)).ok
    assert moves[:2] == [(1, 0), (-1, 0)] and moves[2][0] == -100


async def test_open_inventory_parks_the_cursor_off_the_slots(make_rig):
    """Regression (live run 2026-10-06): the client centres the cursor when the inventory opens,
    right on main slot 13; its hover highlight made that slot unreadable. open_inventory parks
    the cursor on screen.neutral."""
    r = await make_rig()
    res = await r.body.open_inventory()
    assert res.ok and res.detail["parked"] is True
    st = (await r.body.capture()).screen.value
    n = st.widgets["screen.neutral"]
    park = (n.x + n.w / 2, n.y + n.h / 2)
    geo = r.body.window.geometry()
    assert r.client.cursor_pt == geo.frame_to_screen(*park)
    assert r.body.view.cursor_px == park


async def test_capture_right_after_a_hotbar_tap_waits_for_it_to_render(make_rig):
    """Regression (live run 2026-10-06): the HUD still showed the previous slot in frames grabbed
    up to ~70 ms after a hotbar key, so items.select failed on a slot change that had happened.
    Captures after a tapped key wait key_settle_s."""
    import dataclasses
    import time

    from rsg.bodies.pixel.testing import FAST_TUNING

    r = await make_rig(tuning=dataclasses.replace(FAST_TUNING, key_settle_s=0.1))
    grabs: list[float] = []
    grabber = r.body.capture_source.grabber
    orig = grabber.grab

    def grab(region):
        grabs.append(time.monotonic())
        return orig(region)

    grabber.grab = grab
    await r.body.capture()
    assert (await r.body.select_slot(3)).ok
    tapped = r.body.view.input_wall
    assert tapped is not None
    grabs.clear()
    await r.body.capture()
    assert grabs and grabs[0] >= tapped + 0.1 - 1e-3


async def test_capture_right_after_a_gui_click_waits_for_it_to_render(make_rig):
    """Regression (live run 2026-10-06): items.select read the inventory screen right after the
    click that moved flint and steel into the hotbar and saw the pre-click slot."""
    import dataclasses
    import time

    from rsg.bodies.pixel.testing import FAST_TUNING

    r = await make_rig(tuning=dataclasses.replace(FAST_TUNING, key_settle_s=0.1))
    await r.body.open_inventory()
    st = (await r.body.capture()).screen.value
    slot = next(int(k.split(".")[1]) for k in st.widgets if k.startswith("slot."))
    grabs: list[float] = []
    grabber = r.body.capture_source.grabber
    orig = grabber.grab

    def grab(region):
        grabs.append(time.monotonic())
        return orig(region)

    grabber.grab = grab
    assert (await r.body.gui_click(slot, MouseButton.LEFT, False)).ok
    clicked = r.body.view.input_wall
    grabs.clear()
    await r.body.capture()
    assert grabs and grabs[0] >= clicked + 0.1 - 1e-3


async def test_open_inventory_moves_the_cursor_off_the_centre_before_reading_the_screen(make_rig):
    """Live 2026-10-24 EC2 i1: the centred cursor's tooltip (a stone pickaxe on main slot 13) kept the screen from reading
    as the inventory, and park_cursor ran only after that read: every open failed screen_not_opened. The corner park
    comes first."""
    from rsg.bodies.pixel.actuator import CORNER_PX

    r = await make_rig()
    act = r.body.actuator
    order: list[str] = []
    real_corner, real_await = act._park_corner, act._await_screen

    async def corner() -> None:
        order.append("corner")
        await real_corner()

    async def await_screen(ok):
        order.append(f"read@{tuple(round(v) for v in act.view.cursor_px or ())}")
        return await real_await(ok)

    act._park_corner, act._await_screen = corner, await_screen
    res = await r.body.open_inventory()
    assert res.ok and res.detail["parked"] is True
    assert order[0] == "corner" and order[1] == f"read@{tuple(round(v) for v in CORNER_PX)}", order


async def test_a_container_screen_opened_by_the_client_gets_the_cursor_parked(make_rig):
    """Regression (live run 2026-10-06): a crafting table opened with a block use centred the
    cursor on main slot 14, which then read UNKNOWN. The first capture that sees a container
    screen with the client-centred cursor parks it on screen.neutral and re-reads."""
    r = await make_rig()
    await r.body.capture()  # in game
    r.client.screen = "inventory"  # opened without the body's open_inventory (as a block use would)
    obs = await r.body.capture()
    st = obs.screen.value
    n = st.widgets["screen.neutral"]
    park = (n.x + n.w / 2, n.y + n.h / 2)
    assert r.body.view.cursor_px == park and r.body.view.cursor_centred is False
    assert r.client.cursor_pt == r.body.window.geometry().frame_to_screen(*park)
    moves = [e for e in r.client.backend.events if e[0] == "move_to"]
    await r.body.capture()  # no second park
    assert [e for e in r.client.backend.events if e[0] == "move_to"] == moves


async def test_park_after_open_parks_only_when_a_screen_opened(make_rig):
    """Live 2026-10-27 EC2 i2: a furnace opened by a block use left the client-centred cursor on a stone sword; its tooltip
    covered the panel, the screen read as the credits and every furnace click was refused. park_after_open (called after a
    use aimed at a container block) parks the cursor, but never moves it while the screen reads in game."""
    from rsg.bodies.pixel.actuator import CORNER_PX

    r = await make_rig()
    await r.body.capture()  # in game
    moves = lambda: [e for e in r.client.backend.events if e[0] == "move_to"]  # noqa: E731
    before = moves()
    assert await r.body.actuator.park_after_open() is False and moves() == before  # no screen: the camera is left alone
    r.client.screen = "inventory"  # a container opened by the use
    assert await r.body.actuator.park_after_open() is True
    geo = r.body.window.geometry()
    after = moves()[len(before):]
    assert any(e[1] == geo.frame_to_screen(*CORNER_PX) for e in after), after
    assert r.body.view.cursor_centred is False


async def test_the_leased_body_passes_the_pinned_crouch_and_the_park_through():
    from types import SimpleNamespace

    from rsg.commander.direct_skill import release_crouch
    from rsg.core.bodylock import LeasedBody

    calls: list = []

    async def park_after_open():
        calls.append("park")
        return True

    async def hold_sneak(on):
        calls.append(("sneak", on))
        return SimpleNamespace(ok=True)

    raw = SimpleNamespace(sneak_pinned=True, park_after_open=park_after_open, hold_sneak=hold_sneak)
    lock = SimpleNamespace(raw_body=raw)
    lease = SimpleNamespace(_lock=lock, active=True, check=lambda: None)
    body = LeasedBody(lease)  # type: ignore[arg-type]
    assert body.sneak_pinned is True and await body.park_after_open() is True
    # release_crouch read keymap / controller, which the facade lacks: the crouch was never lifted (live 2026-10-27)
    assert await release_crouch(SimpleNamespace(body=body)) is True and ("sneak", False) in calls
