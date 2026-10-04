"""SimBody contract: registry factory, privilege boundary, payload types, pausing, primitives."""

import typing

import pytest
from pydantic import TypeAdapter

from rsg.bodies.sim import SIM_CHANNELS, SimHarness, build_scenario, build_sim_body, make_sim_clock
from rsg.bodies.sim.reasons import SimScenarioLoaded, SimTruth
from rsg.core.body import BodyKind, KeyState, LookMode, MouseButton
from rsg.core.clock import GameClock, PauseController, PauseVariant
from rsg.core.errors import ContractViolation, PrivilegedChannelForbidden, RulesetViolation, WorldPausedError
from rsg.core.events import EventBus, MemorySink
from rsg.core.input_policy import Chord
from rsg.core.observation import CHANNEL_PAYLOAD, ObsChannel, ReadingStatus, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.registry import body_factory
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.worldview import WorldView


def _offline(tier: TimingTier = TimingTier.PAUSE) -> Ruleset:
    return Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST, tier=tier)


def test_registry_factory_resolves_to_build_sim_body_and_refuses_ruleset_modes():
    assert body_factory("sim", _offline()) is build_sim_body
    for rs in (Ruleset.ruleset_run(TimingTier.PAUSE), Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT)):
        clock, _ = make_sim_clock()
        with pytest.raises(RulesetViolation):
            build_sim_body(None, rs, clock, None, scenario="fresh_spawn")
    # the factory also needs the SIM_STATE capability token
    ev = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER)
    clock, _ = make_sim_clock()
    with pytest.raises(PrivilegedChannelForbidden):
        build_sim_body(None, ev, clock, None, scenario="fresh_spawn")


def test_clock_binding_rules():
    w = build_scenario("fresh_spawn", 1)
    started = GameClock()
    started.start()
    with pytest.raises(ContractViolation):
        build_sim_body(None, _offline(), started, None, scenario=w)
    plain = GameClock()
    body = build_sim_body(None, _offline(), plain, None, scenario=w)
    plain.start()
    assert plain.exact and body.world is w


async def test_a_clock_started_before_its_sim_tick_source_was_bound_stays_exact():
    """make_sim_clock(); clock.start(); build_sim_body(...): the clock recorded no start tick,
    so without re-anchoring igt_ticks() would silently fall back to the wall-time estimate
    while igt_exact still claimed True."""
    w = build_scenario("fresh_spawn", 2)
    clock, src = make_sim_clock()
    clock.start()
    body = build_sim_body(None, _offline(), clock, None, scenario=w)
    assert src.world is w and clock.exact
    igt0 = clock.igt_ticks()
    r = await body.wait_ticks(200)
    assert r.ok and r.ticks_elapsed == 200
    assert clock.igt_ticks() - igt0 == 200 and clock.snapshot().igt_exact


async def test_every_channel_payload_validates_and_carries_sim_provenance():
    h = await SimHarness.create("booth_barter_site", seed=1)
    obs = await h.body.capture()
    assert set(obs.readings) == set(SIM_CHANNELS)
    assert ObsChannel.AUDIO not in obs.readings and not h.body.capabilities.has_frames
    for ch, r in obs.readings.items():
        assert r.provenance is Provenance.SIM and r.source == f"sim.{ch.value}"
        if r.known:
            TypeAdapter(CHANNEL_PAYLOAD[ch]).validate_python(r.value)
        else:
            assert r.status is ReadingStatus.UNKNOWN and r.detail
    f3 = obs.f3.value
    assert f3.dimension.value == "minecraft:the_nether" and f3.chunk_relative == (f3.block.x & 15, f3.block.y & 15, f3.block.z & 15)
    assert f3.xyz.x == round(h.world.player.x, 3) and f3.facing.yaw == round(h.world.player.yaw, 1)
    hud = obs.hud.value
    assert len(hud.hotbar) == 9 and hud.saturation_estimate is None and hud.health == 20.0
    # values the simulator does not model are unknown (None), never made-up constants
    assert f3.local_difficulty is None and f3.fps is None and hud.xp_level is None


async def test_worldview_accepts_sim_offline_and_refuses_it_in_ruleset_modes():
    h = await SimHarness.create("fresh_spawn", seed=2)
    v = h.views.latest()
    assert v.position.known and v.dimension.value.value == "minecraft:overworld"
    with pytest.raises(PrivilegedChannelForbidden):
        WorldView.unavailable(RunMode.RULESET_PAUSE).evolve(f3=v.f3)


async def test_pause_freezes_the_world_and_blocks_world_time_primitives():
    h = await SimHarness.create("creeper_at_base", seed=3)
    res = await h.pause.self_test()
    assert res["ok"]
    t0 = h.world.tick
    async with h.pause.think(__import__("rsg.core.clock", fromlist=["PauseReason"]).PauseReason.THINK_STRATEGIST):
        assert h.world.paused and await h.body.confirm_paused()
        with pytest.raises(WorldPausedError):
            await h.body.move(KeyState(forward=True), 10)
        obs = await h.body.capture()
        assert obs.screen.value.screen is ScreenType.PAUSE_MENU and not obs.f3.known
        assert h.world.tick == t0
    assert not h.world.paused and await h.body.confirm_running()
    assert h.pause.accountant.pause_count == 2


async def test_f3_esc_pause_keeps_the_overlay_visible():
    h = await SimHarness.create("fresh_spawn", seed=4)
    await h.body.pause(PauseVariant.F3_ESC)
    obs = await h.body.capture()
    assert obs.screen.value.screen is ScreenType.PAUSE_F3ESC and obs.f3.known
    # the frozen 3D view is visible too: pause-tier perception works offline
    for ch in (ObsChannel.DETECTIONS, ObsChannel.HAZARDS, ObsChannel.SUBTITLES):
        assert obs.get(ch).known, ch
    await h.body.resume()
    await h.body.pause(PauseVariant.ESC_MENU)
    obs = await h.body.capture()
    for ch in (ObsChannel.DETECTIONS, ObsChannel.HAZARDS, ObsChannel.SUBTITLES, ObsChannel.F3):
        assert not obs.get(ch).known, ch
    await h.body.resume()


async def test_world_inputs_fail_while_paused_however_the_pause_was_entered():
    """Body.pause without the PauseController (clock not paused): world inputs must fail
    with sim.paused, not report success for inputs that never happened."""
    h = await SimHarness.create("fresh_spawn", seed=4)
    b = h.body
    await b.pause(PauseVariant.ESC_MENU)
    t0, yaw0 = h.world.tick, h.world.player.yaw
    for call in (b.look(yaw0 + 90.0, 0.0, LookMode.ABS), b.move(KeyState(forward=True), 10), b.attack(3), b.use(2), b.select_slot(3), b.drop(False), b.open_inventory(), b.close_screen(), b.wait_ticks(5)):
        r = await call
        assert not r.ok and r.reason == "sim.paused" and r.ticks_elapsed == 0
    assert h.world.tick == t0 and h.world.player.yaw == yaw0 and h.world.paused
    # "back to game" would resume behind the PauseController's back: refused, still paused
    r = await b.click_widget("pause_menu.back_to_game")
    assert not r.ok and r.reason == "sim.widget_refused" and h.world.paused
    assert (await b.click_widget("pause_menu.options")).ok
    await b.resume()
    assert not h.world.paused and (await b.wait_ticks(5)).ok


async def test_realtime_tier_has_no_thinking_pauses_and_idle_ticks_can_advance_on_capture():
    from rsg.bodies.sim import SimConfig

    h = await SimHarness.create("fresh_spawn", seed=5, tier=TimingTier.REALTIME, config=SimConfig(idle_ticks_per_capture=2))
    with pytest.raises(RulesetViolation):
        await h.pause.pause(__import__("rsg.core.clock", fromlist=["PauseReason"]).PauseReason.ALARM)
    t0 = h.world.tick
    await h.body.capture()
    assert h.world.tick == t0 + 2


async def test_primitives_report_input_success_not_game_effects():
    h = await SimHarness.create("fresh_spawn", seed=6)
    b = h.body
    r = await b.attack(5)  # swinging at the air still pressed the key
    assert r.ok and r.ticks_elapsed == 5
    r = await b.use(1)
    assert r.ok
    r = await b.gui_click(9)
    assert not r.ok and r.reason == "sim.no_screen"
    r = await b.recipe_book_craft("minecraft:stick", 4)
    assert not r.ok and r.reason == "sim.no_screen"
    r = await b.click_widget("death.respawn")
    assert not r.ok and r.reason == "sim.widget_unavailable"
    with pytest.raises(ContractViolation):
        await b.aim_at_screen(10, 10)
    with pytest.raises(ContractViolation):
        await b.press_chord(Chord.F3_C)  # not a sim chord
    assert (await b.press_chord(Chord.F3_B)).ok and h.world.client.hitboxes


async def test_dead_player_inputs_fail_until_respawn_widget():
    h = await SimHarness.create("death_in_nether_items", seed=1)
    b = h.body
    assert not h.world.player.alive
    obs = await b.capture()
    assert obs.screen.value.screen is ScreenType.DEATH and "death.respawn" in obs.screen.value.widgets
    death = obs.get(ObsChannel.DEATH).value
    assert death.dead and death.cause.value == "mob" and death.message.source.startswith("lang:death.")
    r = await b.move(KeyState(forward=True), 5)
    assert not r.ok and r.reason == "sim.player_dead"
    assert (await b.click_widget("death.respawn")).ok
    obs = await b.capture()
    assert obs.get(ObsChannel.DEATH).value.dead is False and obs.f3.value.dimension.value == "minecraft:overworld"


async def test_clock_tracks_exact_ticks_and_scenario_day_time():
    h = await SimHarness.create("dusk_on_surface", seed=7)
    snap = h.clock.snapshot()
    assert snap.igt_exact and snap.day_time_ticks == h.world.day_time
    assert snap.igt_ticks == h.world.scenario_meta["day_time"]
    await h.body.wait_ticks(100)
    assert h.clock.snapshot().day_time_ticks == h.world.day_time


async def test_truth_goes_to_the_eval_sink_not_to_bus_subscribers():
    h = await SimHarness.create("fresh_spawn", seed=8)
    loaded = h.sink.of(SimScenarioLoaded)
    assert len(loaded) == 1 and loaded[0].seed == 8 and len(loaded[0].profile_hash) == 16
    assert "profile" not in loaded[0].to_record()  # no stronghold / End-arrival truth on the bus
    seen: list = []
    h.bus.subscribe(seen.append)
    p = h.world.player
    c = h.world.spawn_mob("creeper", p.dim, (p.x, p.y, p.z + 1.0))
    c.wander_timer = 10**9
    r = await h.body.wait_ticks(40)
    assert r.ok
    kinds = [e.what for e in h.sink.of(SimTruth)]
    assert "explosion" in kinds  # the harness's sink (the run record) has the truth ...
    assert not [e for e in seen if isinstance(e, SimTruth)]  # ... subscribers never see it
    exp = [e for e in h.sink.of(SimTruth) if e.what == "explosion"][0]
    assert exp.data["source"] == "creeper"


async def test_truth_reaches_the_bus_only_on_explicit_opt_in():
    from rsg.bodies.sim import SimConfig

    for publish in (False, True):
        w = build_scenario("fresh_spawn", 3, config=SimConfig(seed=3, publish_truth=publish))
        clock, _ = make_sim_clock(w)
        bus = EventBus()
        seen: list = []
        bus.subscribe(seen.append)
        body = build_sim_body(None, _offline(), clock, bus, scenario=w)
        clock.start()
        p = w.player
        w.spawn_mob("creeper", p.dim, (p.x, p.y, p.z + 1.0)).wander_timer = 10**9
        await body.wait_ticks(40)
        truth = [e.what for e in seen if isinstance(e, SimTruth)]
        assert ("explosion" in truth) is publish
    assert SimConfig().publish_truth is False


async def test_look_noise_is_deterministic_per_seed():
    from rsg.bodies.sim import SimConfig

    yaws = []
    for _ in range(2):
        h = await SimHarness.create("fresh_spawn", seed=9, config=SimConfig(look_noise_deg=0.5))
        await h.body.look(45.0, 10.0, LookMode.ABS)
        yaws.append(h.world.player.yaw)
    assert yaws[0] == yaws[1] and abs(yaws[0] - 45.0) > 0


async def test_capabilities_and_sync_stepping_only_in_training():
    h = await SimHarness.create("fresh_spawn", seed=10)
    caps = h.body.capabilities
    assert caps.kind is BodyKind.SIM and caps.exact_ticks and caps.can_pause and not caps.aim_at_screen and not caps.sync_stepping
    assert caps.pause_variants == {PauseVariant.ESC_MENU, PauseVariant.F3_ESC}
    t = await SimHarness.create("fresh_spawn", seed=10, mode=RunMode.TRAINING)
    assert t.body.capabilities.sync_stepping
