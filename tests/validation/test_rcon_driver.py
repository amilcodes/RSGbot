"""The RCON + bridge driver over the in-memory server (real RCON bytes), and the lab."""

import pytest

from rsg.core.body import LookMode
from rsg.core.units import Dimension
from rsg.validation import commands as C
from rsg.validation.driver import BodyAction, DriverCapability, OfflineDriver
from rsg.validation.errors import DriverCapabilityMissing, RconError
from rsg.validation.lab import Lab
from rsg.validation.testing import FakeServer, FakeServerController, connected_fake_driver, validator_tokens


async def test_capabilities_follow_components():
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens, body=False)
    caps = drv.capabilities()
    assert {DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.GROUND_TRUTH} <= caps
    assert DriverCapability.BODY_ACTIONS not in caps and DriverCapability.INTEGRATED_WORLD not in caps
    with pytest.raises(DriverCapabilityMissing):
        await drv.act(BodyAction(kind="use"))
    with pytest.raises(DriverCapabilityMissing):
        await drv.new_world(1)
    with pytest.raises(DriverCapabilityMissing):
        await drv.grab_frame()
    with pytest.raises(DriverCapabilityMissing):
        drv.game_data()
    drv2, _ = await connected_fake_driver(s, *tokens, controller=FakeServerController(s))
    assert {DriverCapability.BODY_ACTIONS, DriverCapability.WORLD_ROTATION, DriverCapability.PAUSE} <= drv2.capabilities()
    assert drv2.availability().availability.value == "available"


async def test_probe_player_and_world_info():
    _, tokens = validator_tokens()
    s = FakeServer(seed=42)
    s.player.pos = [10.5, 70.0, -3.25]
    s.player.spawn = (1, 64, 2)
    s.player.health = 17.5
    drv, _ = await connected_fake_driver(s, *tokens)
    probe = await drv.probe_player()
    assert probe.health == 17.5 and probe.pos == (10.5, 70.0, -3.25) and probe.dimension is Dimension.OVERWORLD
    assert probe.spawn == (1, 64, 2) and probe.max_health == 20.0 and probe.food == 20 and probe.sleeping is False
    info = await drv.world_info()
    assert info.seed == 42 and info.difficulty == "easy"


async def test_wait_ticks_follows_server_time_and_detects_stalls():
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    t0 = await drv.game_time()
    await drv.wait_ticks(15)
    assert await drv.game_time() - t0 >= 15
    clock = {"t": 0.0}

    async def no_tick_sleep(seconds):  # the server stops ticking: wall time passes, game time does not
        clock["t"] += seconds

    drv._sleep = no_tick_sleep
    drv._monotonic = lambda: clock["t"]
    with pytest.raises(RconError):
        await drv.wait_ticks(5)


async def test_body_actions_reach_the_subject():
    _, tokens = validator_tokens()
    s = FakeServer()
    used = []
    s.on_use = lambda srv: used.append(srv.player.yaw)
    drv, act = await connected_fake_driver(s, *tokens)
    assert (await drv.act(BodyAction(kind="look", yaw=45.0, pitch=10.0))).ok
    assert (await drv.act(BodyAction(kind="use", hold_ticks=3))).ok
    await drv.act(BodyAction(kind="select_slot", slot=2))
    assert used == [45.0] and ("look", (45.0, 10.0, LookMode.ABS)) in act.calls
    with pytest.raises(ValueError):
        await drv.act(BodyAction(kind="look"))


async def test_world_rotation_reconnects():
    _, tokens = validator_tokens()
    s = FakeServer()
    ctrl = FakeServerController(s)
    drv, _ = await connected_fake_driver(s, *tokens, controller=ctrl)
    info = await drv.new_world(99)
    assert info.seed == 99 and ctrl.rotations == 1 and drv.rcon.connected


async def test_lab_restores_rules_and_removes_harness_entities():
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    lab = Lab(drv)
    await lab.set_gamerule("doMobSpawning", False)
    await lab.set_difficulty("normal")
    await lab.summon("zombie", 1, 64, 1)
    s.add_entity("cow", [0, 64, 0])
    assert await lab.count(C.selector("@e", tag=C.HARNESS_TAG)) == 1
    await lab.restore()
    assert s.rules["doMobSpawning"] == "true" and s.difficulty == "easy"
    assert [e.type for e in s.entities] == ["minecraft:cow"]


async def test_lab_measurements():
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    lab = Lab(drv)
    await lab.prepare_subject(max_health=60)
    assert await lab.health() == 60.0 and await lab.max_health() == 60.0
    await lab.reset_damage_stat()
    s.after(3, lambda srv: srv.damage(4.5))
    hit = await lab.wait_health_drop(60.0, timeout_ticks=10)
    assert hit is not None and hit[0] == pytest.approx(4.5)
    assert await lab.damage_stat() == pytest.approx(4.5)
    assert await lab.wait_health_drop(55.5, timeout_ticks=4) is None
    await lab.give("ender_pearl", 3)
    assert await lab.item_count("ender_pearl") == 3
    assert await lab.deaths() == 0
    await lab.kill_subject()
    assert await lab.deaths() == 1 and await lab.item_count("ender_pearl") == 0
    await lab.setblock(1, 64, 1, "obsidian")
    assert await lab.block_is(1, 64, 1, "obsidian") and await lab.block_at(1, 64, 1, ("stone", "obsidian")) == "obsidian"
    assert await lab.spawn_point() is None


async def test_state_body_from_m08_is_a_valid_subject():
    """The M08 StateBody (over its in-process FakeBridge), built with VALIDATION tokens, is a valid subject."""
    from rsg.bodies.state import BridgeTickSource, build_state_body
    from rsg.bodies.state.fake_bridge import FakeBridge
    from rsg.bodies.state.testing import core_facts, synthetic_subtitle_catalog
    from rsg.bodies.state.transport import MemoryTransport
    from rsg.core.clock import GameClock
    from rsg.core.config import Settings
    from rsg.core.events import EventBus
    from rsg.core.ruleset import Channel

    rs, tokens = validator_tokens(Channel.RCON, Channel.COMMANDS, Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL)
    ticks = BridgeTickSource()
    clock = GameClock(tick_source=ticks)
    body = build_state_body(
        Settings(), rs, clock, EventBus(run_id="t"), *tokens[2:], transport=MemoryTransport(FakeBridge()),
        facts=core_facts(), tick_source=ticks, subtitles=synthetic_subtitle_catalog,
    )
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens[:2], body=False)
    drv.body, drv.clock = body, clock
    await drv.start()
    assert DriverCapability.BODY_ACTIONS in drv.capabilities()
    assert (await drv.act(BodyAction(kind="look", yaw=90.0, pitch=0.0))).ok
    await drv.stop()


def test_offline_driver():
    d = OfflineDriver()
    assert d.capabilities() == frozenset() and d.availability().availability.value == "not_configured"
    with pytest.raises(DriverCapabilityMissing):
        d.game_data()
    d2 = OfflineDriver({"chests/x": {}})  # type: ignore[arg-type]
    assert DriverCapability.GAME_DATA in d2.capabilities()
