"""PixelBody end to end over the toy client: capture with the real F3 / screen readers, pauses
confirmed from pixels, aiming, GUI clicks, the input policy, focus loss and exceptions."""

import pytest

from rsg.core.body import KeyState, LookMode, MouseButton
from rsg.core.clock import PauseReason, PauseVariant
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
    assert nxt.meta[META_FOV] == 70.0 and nxt.meta[META_FACING] == Facing(-33.3, 12.5)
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
    ray = CameraModel(1280, 720, 70.0).ray(u, v, Facing(20.0, 10.0))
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
    r.client.backend.clear()
    res = await r.body.recipe_book_craft("minecraft:iron_pickaxe", 2)
    assert res.ok and res.detail["clicks"] == 2
    geo = r.body.window.geometry()
    moves = [e[1] for e in r.client.backend.events if e[0] == "move_to"]
    assert moves[0] == moves[1] == geo.frame_to_screen(rect.x + rect.w / 2, rect.y + rect.h / 2)
    assert r.client.backend.kinds().count("mouse_down") == 2  # two single clicks, never craft-all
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
