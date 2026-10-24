"""Regression tests for the PixelBody's safety and honesty rules (review round 2): stale facings
after turns, camera turns without delta fields, focus configuration, the game-process release
path, window re-verification before clicks, screen-change verification, pause variants and
pause confirmation without a frame."""

from typing import Any

import pytest

from rsg.core.body import KeyState, LookMode, MouseButton
from rsg.core.clock import PauseReason, PauseVariant
from rsg.core.config import InputConfig, PathsConfig, Settings
from rsg.core.errors import ContractViolation, NotConfigured, RulesetViolation
from rsg.core.events import OperatorKill
from rsg.core.input_policy import Chord
from rsg.core.observation import ObsChannel
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode
from rsg.core.units import Facing
from rsg.bodies.pixel.events import UnexpectedPause
from rsg.bodies.pixel.testing import FakeClient, shared_kit
from rsg.perception.detector.camera import CameraModel
from rsg.perception.vision.hints import META_FACING, META_POSITION
from rsg.shell import input as input_mod
from rsg.shell.window import WindowInfo

VALIDATION = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)


def _wrap_listener(client: FakeClient, before: Any) -> None:
    """Run ``before(kind, args)`` ahead of the client's own reaction; it returns False to drop the event."""
    orig = client.backend.listener

    def listener(kind: str, args: tuple[object, ...]) -> None:
        if before(kind, args) is not False and orig is not None:
            orig(kind, args)

    client.backend.listener = listener


# -- facing invalidation ---------------------------------------------------------------------------------


async def test_a_turn_invalidates_the_facing_hint_and_the_fresh_facing(make_rig):
    r = await make_rig()
    r.client.yaw, r.client.pitch = 0.0, 0.0
    await r.body.capture()
    assert (await r.body.capture_source.grab()).meta[META_FACING] == Facing(0.0, 0.0)
    res = await r.body.aim_at_screen(1150.0, 360.0)  # a large yaw turn
    assert res.ok and abs(res.detail["dyaw_deg"]) > 20
    meta = (await r.body.capture_source.grab()).meta
    assert META_FACING not in meta  # never the pre-turn yaw for detections on this frame
    assert r.body.view.fresh_facing(10.0) is None
    await r.body.capture()  # a frame captured after the turn makes the facing valid again
    hint = (await r.body.capture_source.grab()).meta[META_FACING]
    assert hint.yaw == pytest.approx(r.client.yaw, abs=0.05)  # F3 prints one decimal


async def test_consecutive_aims_use_the_post_turn_pitch(make_rig):
    r = await make_rig()
    r.client.yaw, r.client.pitch = 0.0, 0.0
    await r.body.capture()
    first = await r.body.aim_at_screen(640.0, 100.0)  # look up
    assert first.ok and not first.detail["assumed_level"]
    pitch_after = r.client.pitch
    assert pitch_after < -20
    facing = r.client.facing
    u, v = 1150.0, 120.0
    ray = CameraModel(1280, 720, 110.0).ray(u, v, facing)  # the profile default FOV (Quake Pro)
    second = await r.body.aim_at_screen(u, v)  # must read the new pitch, not reuse the stale level one
    assert second.ok and not second.detail["assumed_level"]
    d = r.client.facing.direction()
    assert d.x == pytest.approx(ray[0], abs=3e-3) and d.y == pytest.approx(ray[1], abs=3e-3) and d.z == pytest.approx(ray[2], abs=3e-3)


async def test_the_position_hint_is_left_out_while_moving(make_rig):
    r = await make_rig()
    await r.body.capture()
    assert META_POSITION in (await r.body.capture_source.grab()).meta
    await r.body.set_keys(KeyState(forward=True))
    assert META_POSITION not in (await r.body.capture_source.grab()).meta
    await r.body.set_keys(KeyState(sneak=True))  # sneaking alone does not move
    assert META_POSITION in (await r.body.capture_source.grab()).meta


async def test_an_unreadable_facing_after_an_absolute_turn_is_a_failure(make_rig):
    r = await make_rig()

    def blind_after_turn(kind: str, args: tuple[object, ...]) -> None:
        if kind == "move_relative":
            r.client.f3 = False

    _wrap_listener(r.client, blind_after_turn)
    res = await r.body.look(45.0, 0.0, LookMode.ABS)
    assert not res.ok and res.reason == "pixel.facing_unknown" and res.detail["turns"] == 1


async def test_screen_aiming_refuses_while_the_fov_is_scaled(make_rig):
    r = await make_rig()
    await r.body.capture()
    assert (await r.body.set_keys(KeyState(forward=True, sprint=True))).ok
    res = await r.body.aim_at_screen(900.0, 300.0)
    assert not res.ok and res.reason == "pixel.fov_dynamic" and res.detail["held"] == ["left.control"]
    await r.body.set_keys(KeyState(use=True))
    assert (await r.body.aim_at_screen(900.0, 300.0)).reason == "pixel.fov_dynamic"
    await r.body.set_keys(KeyState())
    assert (await r.body.aim_at_screen(900.0, 300.0)).ok


# -- camera turns need delta fields -----------------------------------------------------------------------


async def test_a_backend_without_camera_turns_never_reports_a_turn(make_rig):
    cl = FakeClient(shared_kit())
    cl.backend.supports_relative_motion = False
    r = await make_rig(client=cl)
    assert not r.body.capabilities.aim_at_screen
    with pytest.raises(NotConfigured):
        await r.body.look(10.0, 0.0, LookMode.REL)
    with pytest.raises(ContractViolation):
        await r.body.aim_at_screen(900.0, 300.0)  # not a capability of this body
    with pytest.raises(NotConfigured):
        await r.body.actuator.aim_at_screen(900.0, 300.0)  # and the actuator refuses on its own
    assert "move_relative" not in r.client.backend.kinds() and r.client.yaw == 0.0


def test_pynput_relative_motion_refuses_and_ruleset_builds_refuse_the_fallback(monkeypatch):
    pyn = object.__new__(input_mod.PynputBackend)  # no pynput import needed for the refusal
    assert pyn.supports_relative_motion is False
    with pytest.raises(NotConfigured):
        pyn.move_relative(5, 0)

    def no_quartz(target_pid: int | None = None) -> None:
        raise NotConfigured("shell.input", "no Quartz here")

    class StubPynput:
        name = "pynput"
        supports_relative_motion = False

    monkeypatch.setattr(input_mod, "QuartzBackend", no_quartz)
    monkeypatch.setattr(input_mod, "PynputBackend", StubPynput)
    assert input_mod.make_backend().name == "pynput"  # a tool outside ruleset runs may fall back
    with pytest.raises(NotConfigured):
        input_mod.make_backend(allow_fallback=False)


# -- focus configuration and the release target ---------------------------------------------------------


async def test_the_focus_check_cannot_be_switched_off_in_ruleset_runs(make_rig, tmp_path):
    off = Settings(paths=PathsConfig(calibration_dir=tmp_path), input=InputConfig(require_focus=False))
    with pytest.raises(RulesetViolation):
        await make_rig(settings=off, start=False)
    r = await make_rig(settings=off, ruleset=VALIDATION, start=False)  # an injected (test) backend: honoured
    assert not r.body.controller.focus.require


def test_the_real_os_stream_never_runs_without_the_focus_check(monkeypatch):
    from rsg.bodies import pixel as pixel_mod
    from rsg.core.clock import GameClock
    from rsg.core.events import EventBus
    from rsg.shell.fakes import CallableGrabber, StaticFocusProbe, StaticWindowLister, game_window

    monkeypatch.setattr(pixel_mod, "require_os_permissions", lambda: None)
    cl = FakeClient(shared_kit())
    gw = game_window()
    probe = StaticFocusProbe()
    probe.focus(gw)
    off = Settings(input=InputConfig(require_focus=False))
    with pytest.raises(RulesetViolation, match="frontmost"):
        pixel_mod.build_pixel_body(
            off, VALIDATION, GameClock(), EventBus(), sources=shared_kit().sources(), lister=StaticWindowLister([gw]),
            focus_probe=probe, grabber=CallableGrabber(cl.render), machine_id="m",
        )


async def test_focus_loss_releases_go_to_the_game_process(make_rig):
    r = await make_rig()
    assert r.client.backend.target_pid == r.window.owner_pid  # wired from the located window
    await r.body.set_keys(KeyState(forward=True, attack=True))
    r.focus.blur()
    res = await r.body.set_keys(KeyState(forward=True))
    assert not res.ok and res.reason == "pixel.focus_lost"
    assert set(r.client.backend.target_releases) == {"w", "mouse.left"} and r.client.backend.down == set()


async def test_the_kill_is_published_even_when_releasing_fails(make_rig):
    from rsg.core.bodylock import BodyLock, Priority

    r = await make_rig()
    lock = BodyLock(r.body, publish=r.bus.publish)
    r.body.bind_lock(lock)

    def broken_kill(reason: str = "") -> list[str]:
        raise RuntimeError("release failed")

    r.body.controller.kill = broken_kill  # type: ignore[method-assign]
    lease = await r.body.kill_switch.trigger("operator")
    assert r.sink.of(OperatorKill) and lease is not None and lease.priority is Priority.OPERATOR


# -- clicks re-verify the window ------------------------------------------------------------------------------


async def test_clicks_follow_a_moved_window_and_refuse_a_closed_one(make_rig):
    r = await make_rig()
    await r.body.open_inventory()
    st = (await r.body.capture()).screen.value
    slot = next(int(k.split(".")[1]) for k in st.widgets if k.startswith("slot."))
    rect = st.widgets[f"slot.{slot}"]
    w = r.window
    moved = WindowInfo(w.window_id, w.owner_pid, w.owner_name, w.title, (400.0, 200.0, *w.bounds_pt[2:]), w.scale)
    r.lister.windows = [moved]  # the operator moved it; the capture has not re-verified yet
    r.client.backend.clear()
    res = await r.body.gui_click(slot, MouseButton.LEFT, False)
    assert res.ok
    first_move = next(e[1] for e in r.client.backend.events if e[0] == "move_to")
    geo = r.body.window.geometry()
    assert geo.content_pt[0] == 400.0 and first_move == geo.frame_to_screen(rect.x + rect.w / 2, rect.y + rect.h / 2)
    r.lister.windows = []  # closed
    r.client.backend.clear()
    res = await r.body.gui_click(slot, MouseButton.LEFT, False)
    assert not res.ok and res.reason == "pixel.window_changed"
    assert "move_to" not in r.client.backend.kinds()  # the real cursor never left for another app


# -- screens are verified ------------------------------------------------------------------------------------


async def test_open_and_close_verify_the_screen_changed(make_rig):
    r = await make_rig()
    drop_e = {"on": True}

    def swallow_e(kind: str, args: tuple[object, ...]) -> bool:
        return not (drop_e["on"] and kind == "key_down" and args[0] == "e")

    _wrap_listener(r.client, swallow_e)
    res = await r.body.open_inventory()
    assert not res.ok and res.reason == "pixel.screen_not_opened" and r.client.screen == "in_game"
    drop_e["on"] = False
    assert (await r.body.open_inventory()).ok and r.client.screen == "inventory"
    drop_e["on"] = True
    res = await r.body.close_screen()
    assert not res.ok and res.reason == "pixel.cannot_close" and r.client.screen == "inventory"
    drop_e["on"] = False
    assert (await r.body.close_screen()).ok and r.client.screen == "in_game"


async def test_chords_need_the_in_game_view_and_pie_digits_report_the_slot(make_rig):
    r = await make_rig()
    await r.body.open_inventory()
    r.client.backend.clear()
    res = await r.body.press_chord(Chord.PIE_3)
    assert not res.ok and res.reason == "pixel.not_in_game" and r.client.backend.pressed() == []
    hb = r.body.view.hitboxes_on
    assert (await r.body.press_chord(Chord.F3_B)).reason == "pixel.not_in_game" and r.body.view.hitboxes_on == hb
    await r.body.close_screen()
    res = await r.body.press_chord(Chord.PIE_3)
    assert res.ok and res.detail["hotbar_slot_selected"] == 2 and r.client.hotbar_slot == 2


# -- pausing ----------------------------------------------------------------------------------------------------


async def test_pause_check_without_a_frame_answers_not_confirmed(make_rig):
    r = await make_rig()
    await r.body.set_keys(KeyState(forward=True))
    r.lister.windows = []
    r.body.capture_source._count = 0  # the next grab re-verifies the window
    assert await r.body.confirm_paused() is False
    assert "no frame" in r.body.last_pause_check.reason and r.body.controller.held == frozenset()
    r.body.capture_source._count = 0
    assert await r.body.confirm_running() is False


async def test_pausing_from_an_unread_screen_still_presses(make_rig):
    kit = shared_kit()
    r = await make_rig(sources=[kit.sources()[0]])  # F3 only: the screen cannot be read
    res = await r.body.actuator.pause(PauseVariant.ESC_MENU)
    assert res.ok and res.detail["from"] is None and r.client.screen == "pause_menu"


async def test_the_other_pause_variant_is_left_and_the_requested_one_pressed(make_rig):
    r = await make_rig(ruleset=VALIDATION)
    r.client.screen = "pause_menu"  # e.g. the client's own focus-loss pause
    res = await r.body.actuator.pause(PauseVariant.F3_ESC)
    assert res.ok and r.client.screen == "pause_f3esc" and r.body.view.pause_requested is PauseVariant.F3_ESC
    assert (await r.body.actuator.pause(PauseVariant.F3_ESC)).detail == {"already": "pause_f3esc"}
    await r.body.actuator.resume()
    assert r.client.screen == "in_game"


async def test_a_stale_pause_request_does_not_hide_an_unexpected_pause(make_rig):
    r = await make_rig()
    view = r.body.view
    view.request_pause(PauseVariant.ESC_MENU)
    view.pause_requested_wall = view.wall() - 10.0  # pressed long ago, never confirmed
    await r.body.capture()  # IN_GAME: the stale request is cleared
    assert view.pause_requested is None
    view.request_pause(PauseVariant.ESC_MENU)
    view.pause_requested_wall = view.wall() - 10.0
    r.client.screen = "pause_menu"  # a menu over a world the clock still counts
    await r.body.capture()
    assert r.sink.of(UnexpectedPause)


async def test_a_confirmed_pause_is_not_reported_as_unexpected(make_rig):
    r = await make_rig()
    pc = r.pause_controller()
    async with pc.think(PauseReason.THINK_STRATEGIST):
        r.body.view.pause_requested_wall = r.body.view.wall() - 60.0  # a long think
        await r.body.observe(frozenset({ObsChannel.SCREEN}))
    assert not r.sink.of(UnexpectedPause)


async def test_an_unowned_pause_is_resumed_when_auto_resume_is_on(make_rig):
    """Live S1 attempt 1 (2026-10-06): a late move-pause-check pause froze the world behind the
    controller's back. With ``auto_resume_unexpected`` the body resumes such a pause screen."""
    import asyncio

    r = await make_rig()
    r.body.auto_resume_unexpected = True
    r.body.auto_resume_delay_s = 0.0
    r.client.screen = "pause_menu"
    await r.body.capture()
    for _ in range(50):
        if r.client.screen == "in_game":
            break
        await asyncio.sleep(0.01)
    assert r.client.screen == "in_game" and r.body.auto_resumes == 1


async def test_an_unowned_pause_is_left_alone_by_default(make_rig):
    import asyncio

    r = await make_rig()
    r.client.screen = "pause_menu"
    await r.body.capture()
    await asyncio.sleep(0.05)
    assert r.client.screen == "pause_menu" and r.body.auto_resumes == 0


def test_detector_facts_carry_the_player_eye_heights():
    """Live S1 2026-10-06: without the player's eye heights the classical hazard readings had no
    ground distances and the motor refused every flammable placement and break lava check."""
    from rsg.bodies.pixel import body_fact_view
    from rsg.core.knowledge import FactBase
    from rsg.perception.detector.entity_sizes import EntitySizeTable

    core = FactBase.load_core()
    assert EntitySizeTable(core).player_eye_height() is None  # perception itself still fails closed
    view = body_fact_view(core)
    t = EntitySizeTable(view)
    assert t.standing_eye_height() == 1.62 and t.sneak_eye_height() == 1.27 and t.player_eye_height() == 1.27
    assert "player.eye_height" in view and set(core.ids()) <= set(view.ids())


async def test_a_closed_f3_overlay_is_reopened_in_game_when_keep_f3_open(make_rig):
    """Live micro-bench T1 (2026-10-06, snowy anchors): a pause chord left the F3 overlay closed;
    the skill failed motor.f3_unreadable and the attempt froze. With ``keep_f3_open`` the body
    taps F3 once the overlay has read closed in game for a moment, and reads it again."""
    r = await make_rig()
    r.body.keep_f3_open = True
    r.body.f3_heal_after_s = 0.0
    r.client.f3 = False
    obs = await r.body.capture()  # first "not visible": remembered, no tap yet
    assert obs.f3.value_or_none() is None and r.body.f3_heals == 0
    obs = await r.body.capture()  # still closed: one F3 tap, then a fresh capture
    assert r.client.f3 is True and r.body.f3_heals == 1
    assert obs.f3.value_or_none() is not None
    r.client.f3 = False
    await r.body.capture()
    await r.body.capture()
    assert r.body.f3_heals == 1 and r.client.f3 is False  # rate-limited: never toggles in a loop


async def test_a_closed_f3_overlay_is_left_alone_by_default_and_on_pause_screens(make_rig):
    r = await make_rig()
    r.client.f3 = False
    await r.body.capture()
    await r.body.capture()
    assert r.body.f3_heals == 0 and r.client.f3 is False
    r.body.keep_f3_open = True
    r.body.f3_heal_after_s = 0.0
    r.client.screen = "pause_menu"
    await r.body.capture()
    await r.body.capture()
    assert r.body.f3_heals == 0 and r.client.f3 is False


async def test_a_screen_no_reader_knows_is_closed_with_escape(make_rig):
    """Live 2026-10-23 RSGW-56: a use on a villager opened its trades; the screen read 'unknown' and every close was
    refused (pixel.cannot_close) for 10+ minutes. Esc closes any such screen in vanilla."""
    r = await make_rig()
    r.client.screen = "merchant"
    st = await r.body.read_screen() if hasattr(r.body, "read_screen") else None
    res = await r.body.close_screen()
    assert res.ok and r.client.screen == "in_game", (res, st)
    assert res.detail == {"closed": "unknown"}


async def test_a_screen_read_as_credits_is_closed_with_escape(make_rig):
    """Live 2026-10-24 EC2 i1: an inventory left open under an item tooltip read as the credits screen (green attribute
    lines on a dark frame); the close was refused (pixel.cannot_close) and every action failed not_in_game for 7 min.
    Esc closes it (and skips the real end poem)."""
    r = await make_rig()
    r.client.screen = "credits"
    res = await r.body.close_screen()
    assert res.ok and r.client.screen == "in_game", res
    assert res.detail == {"closed": "credits"}
