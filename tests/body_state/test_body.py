"""StateBody end to end over the in-process FakeBridge (no Node needed)."""

import asyncio

import pytest

from rsg.core.body import KeyState, LookMode, MouseButton
from rsg.core.clock import PauseController, PauseReason, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import ContractViolation, InputDenied, NotConfigured, WorldPausedError
from rsg.core.events import RulesetViolationAttempt
from rsg.core.input_policy import Chord
from rsg.core.observation import ObsChannel, ReadingStatus, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.units import Facing, facing_from_mineflayer
from rsg.bodies.state import build_state_body
from rsg.bodies.state.fake_bridge import FakeBridge
from rsg.bodies.state.parity import payload_type_ok
from rsg.bodies.state.sources import STATE_CHANNELS
from rsg.bodies.state.testing import connected_state_body, core_facts, rehearsal_tokens
from rsg.bodies.state.transport import WebSocketTransport


async def test_capture_serves_every_state_channel_with_state_los_provenance():
    h = await connected_state_body()
    obs = await h.body.capture()
    assert obs.body_kind == "state"
    for ch in STATE_CHANNELS:
        r = obs.readings[ch]
        assert r.provenance is Provenance.STATE_LOS
        assert r.source == f"state.{ch.value}"
        if r.known:
            assert payload_type_ok(ch, r.value), ch
    assert obs.get(ObsChannel.AUDIO).status is ReadingStatus.UNAVAILABLE
    f3 = obs.f3.value
    assert f3.xyz.x == 0.5 and f3.block.y == 64
    hud = obs.hud.value
    assert hud.saturation_estimate is None
    assert hud.hotbar[0].stack.item == "minecraft:cobblestone"
    dets = obs.readings[ObsChannel.DETECTIONS].value
    classes = {d.cls for d in dets}
    assert "entity.minecraft.cow" in classes
    assert "entity.minecraft.zombie" not in classes  # behind the wall
    assert f3.entities_rendered == 2  # ...yet the F3 counter renders it (frustum only)
    hazards = obs.readings[ObsChannel.HAZARDS].value
    assert any(z.kind.value == "lava" for z in hazards)
    assert obs.readings[ObsChannel.EYE_TRACK].status is ReadingStatus.UNKNOWN
    await h.body.stop()


async def test_clock_is_exact_from_the_bridge_world_age():
    h = await connected_state_body()
    t0 = h.clock.igt_ticks()
    await h.body.wait_ticks(40)
    await asyncio.sleep(0)
    assert h.clock.igt_ticks() - t0 == 40
    assert h.clock.exact


async def test_look_converts_f3_degrees_to_mineflayer_radians():
    h = await connected_state_body()
    r = await h.body.look(90.0, 10.0)  # west, slightly down
    assert r.ok and r.ticks_elapsed >= 1
    f = facing_from_mineflayer(h.fake.world.yaw, h.fake.world.pitch)
    assert f.yaw == pytest.approx(90.0) and f.pitch == pytest.approx(10.0)
    await h.body.look(-30.0, -5.0, LookMode.REL)  # 30 deg anticlockwise, 5 deg up
    f = facing_from_mineflayer(h.fake.world.yaw, h.fake.world.pitch)
    assert f.yaw == pytest.approx(60.0) and f.pitch == pytest.approx(5.0)
    obs = await h.body.capture()
    assert obs.f3.value.facing == Facing(60.0, 5.0)


async def test_aim_at_screen_inverts_the_camera_model():
    h = await connected_state_body()
    obs = await h.body.capture()
    cow = next(d for d in obs.readings[ObsChannel.DETECTIONS].value if d.cls == "entity.minecraft.cow")
    await h.body.aim_at_screen(*cow.center_px)
    obs2 = await h.body.capture()
    cow2 = next(d for d in obs2.readings[ObsChannel.DETECTIONS].value if d.cls == "entity.minecraft.cow")
    assert abs(cow2.yaw_offset_deg) < 0.05 and abs(cow2.pitch_offset_deg) < 0.05
    assert cow2.center_px == pytest.approx((640.0, 360.0), abs=0.5)


async def test_move_attack_use_and_slots():
    h = await connected_state_body()
    z0 = h.fake.world.pos[2]
    r = await h.body.move(KeyState(forward=True), 5)
    assert r.ok and r.ticks_elapsed == 5
    assert h.fake.world.pos[2] < z0
    await h.body.look(0.0, 89.0)
    r = await h.body.attack(10)
    assert r.ok and r.detail["target"] == "block"
    assert ("dug", tuple(r.detail["block"])) in h.fake.log
    r = await h.body.select_slot(1)
    assert r.ok and h.fake.world.selected_slot == 1
    r = await h.body.use(1)
    assert r.ok
    with pytest.raises(ValueError):
        await h.body.select_slot(9)


async def test_gui_click_travels_a_cursor_path_before_clicking():
    h = await connected_state_body()
    seen = []
    h.parts.actuator.observers.append(seen.append)
    await h.body.open_inventory()
    await h.body.capture()
    age = h.fake.world.age
    r = await h.body.gui_click(36, MouseButton.LEFT, False)
    assert r.ok
    end = [rec for rec in seen if rec.name == "gui_click" and rec.phase == "end"][0]
    assert len(end.cursor_path) >= 3
    assert h.fake.world.age - age == len(end.cursor_path) - 1
    target = h.parts.geometry.slot_center_px(ScreenType.INVENTORY, 36)
    assert (end.cursor_path[-1].x, end.cursor_path[-1].y) == pytest.approx(target)
    assert h.fake.log[-1] == ("click", 36, "left", False)
    obs = await h.body.capture()
    assert obs.screen.value.screen is ScreenType.INVENTORY and len(obs.screen.value.slots) == 46
    await h.body.close_screen()


async def test_ruleset_input_denials_hold_in_rehearsal_too():
    h = await connected_state_body()
    with pytest.raises(InputDenied):
        await h.body.click_widget("pause_menu.save_and_quit")
    with pytest.raises(InputDenied):
        await h.body.press_chord(Chord.ESC)  # pause chords only through Body.pause
    with pytest.raises(ContractViolation):
        await h.body.press_chord(Chord.F3_C)  # not a state-body chord


async def test_f3_chord_closes_the_overlay_and_the_f3_reading_turns_unknown():
    h = await connected_state_body()
    r = await h.body.press_chord(Chord.F3)
    assert r.ok
    obs = await h.body.capture()
    assert obs.f3.status is ReadingStatus.UNKNOWN


async def test_pause_tier_rehearsal_pauses_with_freeze_and_blocks_world_actions():
    h = await connected_state_body(freeze=True)
    pause = PauseController(h.ruleset, h.clock, h.body, publish=h.bus.publish)
    report = await pause.self_test()
    assert report["ok"], report
    async with pause.think(PauseReason.THINK_STRATEGIST):
        assert await h.body.confirm_paused()
        obs = await h.body.capture()
        assert obs.screen.value.screen is ScreenType.PAUSE_MENU
        with pytest.raises(WorldPausedError):
            await h.body.move(KeyState(forward=True), 2)
        age = h.fake.world.age
    assert await h.body.confirm_running()
    assert h.fake.world.age == age


async def test_body_without_freeze_cannot_pause():
    h = await connected_state_body(freeze=False)
    assert not h.body.capabilities.can_pause
    with pytest.raises(ContractViolation):
        await h.body.pause(PauseVariant.ESC_MENU)


async def test_death_and_respawn_widget():
    h = await connected_state_body()
    h.fake.kill()
    h.fake.push_snapshot()
    await asyncio.sleep(0)
    obs = await h.body.capture()
    death = obs.readings[ObsChannel.DEATH].value
    assert death.dead and death.cause.value == "lava" and death.cause.items_lost
    assert obs.screen.value.screen is ScreenType.DEATH
    assert "death.respawn" in obs.screen.value.widgets
    r = await h.body.click_widget("death.respawn")
    assert r.ok
    h.fake.push_snapshot()
    await asyncio.sleep(0)
    obs = await h.body.capture()
    assert not obs.readings[ObsChannel.DEATH].value.dead


async def test_subtitles_use_the_jar_catalog_and_direction():
    h = await connected_state_body()
    h.fake.hear("entity.creeper.primed", (6.5, 64.0, 0.5))  # due east of a player facing north: on the right
    h.fake.hear("ambient.cave", (0.5, 64.0, 5.0))  # no subtitle key
    h.fake.push_snapshot()
    await asyncio.sleep(0)
    obs = await h.body.capture()
    subs = obs.readings[ObsChannel.SUBTITLES].value
    assert [s.text for s in subs] == ["Synthetic hiss"]
    assert subs[0].key == "entity.creeper.primed"
    assert subs[0].direction.value == "right"


async def test_stale_snapshot_is_reported_stale_then_unavailable():
    h = await connected_state_body()
    t = h.parts.tuning
    h.parts.client.latest_wall -= (t.snapshot_stale_s + t.snapshot_max_age_s) / 2
    obs = await h.body.capture()
    assert obs.f3.status is ReadingStatus.STALE and obs.f3.confidence < 1.0
    h.parts.client.latest_wall -= t.snapshot_max_age_s
    obs = await h.body.capture()
    assert obs.f3.status is ReadingStatus.UNAVAILABLE and obs.f3.value is None


async def test_a_lost_bridge_never_keeps_serving_its_last_snapshot():
    h = await connected_state_body(freeze=True)
    await h.body.pause(PauseVariant.ESC_MENU)
    h.fake.push_snapshot()
    await asyncio.sleep(0)
    assert (await h.body.capture()).screen.value.screen is ScreenType.PAUSE_MENU
    h.fake.drop_connection()
    await asyncio.sleep(0)
    assert h.parts.client.latest is not None  # the last snapshot is still held...
    obs = await h.body.capture()
    for ch in STATE_CHANNELS:
        assert obs.readings[ch].status is ReadingStatus.UNAVAILABLE, ch  # ...but never served
    assert not await h.body.confirm_paused(), "a stale pause screen must not confirm a pause"
    assert not await h.body.confirm_running()


async def test_start_returns_with_a_world_tick_so_the_clock_anchors_exactly():
    h = await connected_state_body()
    assert h.clock._start_tick is not None
    assert h.parts.client.latest is not None and h.parts.client.latest.server_tick is not None
    assert h.fake.calls[:3] == [("hello", h.fake.calls[0][1]), ("subscribe", h.fake.calls[1][1]), ("snapshot", {})]


async def test_start_fails_closed_when_the_bot_never_spawns():
    from rsg.core.errors import Unavailable

    from rsg.bodies.state.constants import StateBodyTuning

    rs, tokens = rehearsal_tokens()
    from rsg.core.clock import GameClock
    from rsg.core.events import EventBus
    from rsg.bodies.state.transport import MemoryTransport

    fake = FakeBridge(spawned=False)
    body = build_state_body(
        Settings(), rs, GameClock(), EventBus(), *tokens, transport=MemoryTransport(fake), facts=core_facts(),
        tuning=StateBodyTuning(spawn_timeout_s=0.3),
    )
    with pytest.raises(Unavailable):
        await body.start()
    from rsg.bodies.state import parts_of

    assert not parts_of(body).client.connected, "the session slot is released"


async def test_set_keys_holds_the_mouse_buttons_like_the_pixel_body():
    h = await connected_state_body()
    await h.body.look(0.0, 89.0)
    h.fake.world.blocks[(0, 62, 0)] = "stone"
    r = await h.body.set_keys(KeyState(attack=True))
    assert r.ok and h.fake.held_buttons["attack"]
    await h.body.wait_ticks(20)
    dug = [e for e in h.fake.log if e[0] == "dug"]
    assert len(dug) >= 2, "a held attack keeps breaking blocks"
    await h.body.set_keys(KeyState(forward=True))
    assert not h.fake.held_buttons["attack"]
    assert h.fake.calls[-1] == ("set_controls", {
        "controls": {"forward": True, "back": False, "left": False, "right": False, "jump": False, "sneak": False, "sprint": False},
        "buttons": {"attack": False, "use": False},
    })
    await h.body.set_keys(KeyState(use=True))
    await h.body.wait_ticks(9)
    assert len([e for e in h.fake.log if e[0] == "use_repeat"]) == 2
    await h.body.release_all()
    assert not h.fake.held_buttons["use"]


async def test_bridge_handler_errors_become_failures_not_exceptions():
    from rsg.bodies.state.protocol import RpcErrorCode

    h = await connected_state_body()
    h.fake.fail_next("close_screen", RpcErrorCode.INTERNAL, "closeWindow rejected")
    r = await h.body.close_screen()
    assert not r.ok and r.reason == "state.action_failed"
    assert r.detail["code"] == RpcErrorCode.INTERNAL and r.detail["unexpected"]
    h.fake.fail_next("look", RpcErrorCode.INTERNAL, "boom")
    r = await h.body.look(10.0, 0.0)
    assert not r.ok and r.reason == "state.action_failed"


async def test_an_unconfirmed_freeze_is_not_a_pause():
    h = await connected_state_body(freeze=True)
    h.fake.freeze_fails = True
    r = await h.body.pause(PauseVariant.ESC_MENU)
    assert not r.ok
    assert await h.parts.actuator.query_paused() is False
    assert not await h.body.confirm_paused()
    from rsg.core.errors import Unavailable

    pause = PauseController(h.ruleset, h.clock, h.body, publish=h.bus.publish)
    with pytest.raises(Unavailable):
        await pause.pause(PauseReason.THINK_STRATEGIST)
    assert not h.clock.paused


async def test_recipe_book_craft_sends_single_requests():
    h = await connected_state_body()
    await h.body.open_inventory()
    await h.body.click_widget("inventory.recipe_book_toggle")
    r = await h.body.recipe_book_craft("minecraft:oak_planks", 2)
    assert r.ok and r.detail["requests"] == 2
    assert [e for e in h.fake.log if e[0] == "craft_request"] == [("craft_request", "minecraft:oak_planks", False)] * 2


async def test_privileged_leak_on_los_session_is_refused_and_logged():
    fake = FakeBridge()
    h = await connected_state_body(fake=fake)
    before = h.parts.client.latest.seq
    fake.leak_privileged = True
    fake.push_snapshot()
    await asyncio.sleep(0)
    assert h.parts.client.latest.seq == before
    assert h.parts.client.privileged_leaks == 1
    assert h.sink.of(RulesetViolationAttempt)


async def test_start_without_a_bridge_raises_not_configured(unused_tcp_port):
    rs, tokens = rehearsal_tokens()
    from rsg.core.clock import GameClock
    from rsg.core.events import EventBus

    body = build_state_body(
        Settings(), rs, GameClock(), EventBus(), *tokens,
        transport=WebSocketTransport(f"ws://127.0.0.1:{unused_tcp_port}", connect_timeout_s=2.0), facts=core_facts(),
    )
    with pytest.raises(NotConfigured):
        await body.start()
    obs = await body.capture()
    assert obs.f3.status is ReadingStatus.UNAVAILABLE


async def test_release_all_never_raises_when_disconnected():
    h = await connected_state_body()
    h.fake.drop_connection()
    await asyncio.sleep(0)
    r = await h.body.release_all()
    assert not r.ok and r.reason == "core.unavailable"
