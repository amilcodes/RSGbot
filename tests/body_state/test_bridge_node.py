"""The Node bridge itself: its node --test suite, and the Python client over a real WebSocket.

Runs the bridge with ``--world fake`` (the FakeWorld double), so no Minecraft server is needed.
Skipped when node or ``npm install`` is missing. A live 1.16.1 server run is untested_integration.
"""

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from rsg.core.config import BridgeConfig, Settings
from rsg.core.errors import InputDenied, PrivilegedChannelForbidden
from rsg.bodies.state.client import StateBridgeClient, TeacherBridgeClient
from rsg.bodies.state.process import BridgeProcess, check_bridge_installed
from rsg.bodies.state.protocol import WireSnapshot
from rsg.bodies.state.testing import rehearsal_tokens, session_config_for_tests, teacher_tokens
from rsg.bodies.state.transport import WebSocketTransport

BRIDGE = Path(__file__).resolve().parents[2] / "bridge" / "mineflayer"
NODE = shutil.which("node")
INSTALLED = NODE is not None and (BRIDGE / "node_modules" / "mineflayer").is_dir() and (BRIDGE / "node_modules" / "ws").is_dir()
needs_node = pytest.mark.skipif(not INSTALLED, reason="node and `npm install` in bridge/mineflayer are required")


@needs_node
def test_node_unit_suite_passes():
    out = subprocess.run([NODE, "--test", "test/"], cwd=BRIDGE, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-2000:]
    assert "fail 0" in out.stdout


def _settings(port: int) -> Settings:
    return Settings(bridge=BridgeConfig(bridge_port=port))


@needs_node
async def test_python_client_over_websocket_against_the_real_bridge(unused_tcp_port):
    _, tokens = rehearsal_tokens()
    settings = _settings(unused_tcp_port)
    proc = BridgeProcess(*tokens, settings=settings, world="fake")
    url = await proc.start()
    assert proc._drain_out is not None and not proc._drain_out.done(), "stdout keeps being drained after the handshake"
    try:
        client = StateBridgeClient(*tokens, transport=WebSocketTransport(url), config=session_config_for_tests(settings))
        hello = await client.connect()
        assert hello.world == "fake" and hello.mode == "los" and hello.game_version == "1.16.1"
        assert hello.frozen is False
        snap = await client.wait_snapshot(timeout_s=3.0)
        assert snap.server_tick is not None
        assert isinstance(snap, WireSnapshot) and snap.spawned and snap.privileged is None
        names = {e.name for e in snap.entities}
        assert "cow" in names and "zombie" not in names  # the Node LOS filter at work
        assert snap.f3.entities_rendered == 2 and snap.f3.entities_loaded == 3
        r = await client.call("look", yaw=0.5, pitch=0.0)
        assert r["settled"] and r["ticks"] >= 2
        r = await client.call("move", controls={"forward": True}, ticks=4)
        assert r["ticks"] == 4
        assert (await client.call("chord", chord="shift+f3"))["pie_open"]
        with pytest.raises(InputDenied):
            await client.call("click_widget", widget="pause_menu.save_and_quit")
        later = await client.wait_snapshot(after_seq=client.latest.seq, timeout_s=3.0)
        assert later.pie is not None and later.pie.path == ["root"]
        assert later.player.pos[2] < snap.player.pos[2] or later.player.pos[0] != snap.player.pos[0]
        await client.close()
    finally:
        await proc.stop()


@needs_node
async def test_state_body_over_the_real_bridge_anchors_the_clock_and_lifts_a_left_freeze(unused_tcp_port):
    from rsg.core.body import KeyState
    from rsg.core.clock import GameClock, PauseVariant
    from rsg.core.events import EventBus
    from rsg.bodies.state import BridgeTickSource, build_state_body, parts_of
    from rsg.bodies.state.testing import core_facts

    rs, tokens = rehearsal_tokens()
    settings = _settings(unused_tcp_port)
    proc = BridgeProcess(*tokens, settings=settings, world="fake")
    url = await proc.start()
    try:
        ticks = BridgeTickSource()
        clock = GameClock(tick_source=ticks)
        body = build_state_body(settings, rs, clock, EventBus(), *tokens, transport=WebSocketTransport(url),
                                facts=core_facts(), tick_source=ticks, freeze=True)
        await body.start()
        clock.start()
        assert clock._start_tick is not None, "start() returns only once a world tick is known"
        parts = parts_of(body)
        # the pie chart follows the core profiler path to the spawner (FakeWorld has one loaded)
        assert (await parts.client.call("chord", chord="shift+f3"))["pie_open"]
        for digit in (1, 1, 1, 2):
            await parts.client.call("chord", chord=f"pie+{digit}")
        snap = await parts.client.wait_snapshot(after_seq=parts.client.latest.seq, timeout_s=3.0)
        assert snap.pie.path == ["root", "tick", "level", "entities", "blockEntities"]
        assert any(e.name == "mob_spawner" for e in snap.pie.entries)
        r = await body.set_keys(KeyState(attack=True))
        assert r.ok
        await body.set_keys(KeyState())
        r = await body.pause(PauseVariant.ESC_MENU)
        assert r.ok and await parts.actuator.query_paused()
        await body.stop()  # the session ends while frozen ...
        await asyncio.sleep(0.2)
        again = StateBridgeClient(*tokens, transport=WebSocketTransport(url), config=session_config_for_tests(settings))
        hello = await again.connect()
        assert hello.frozen is False, "... and the bridge lifted the freeze it left behind"
        assert (await again.call("status"))["frozen"] is False
        await again.close()
    finally:
        await proc.stop()


@needs_node
async def test_real_bridge_refuses_full_sessions_unless_allowed(unused_tcp_port):
    rs, tokens = teacher_tokens()
    settings = _settings(unused_tcp_port)
    proc = BridgeProcess(*tokens, settings=settings, world="fake", allow_full=False)
    url = await proc.start()
    try:
        teacher = TeacherBridgeClient(*tokens, transport=WebSocketTransport(url), config=session_config_for_tests(settings))
        with pytest.raises(PrivilegedChannelForbidden):
            await teacher.connect()
        await teacher.close()
    finally:
        await proc.stop()
    proc2 = BridgeProcess(*tokens, settings=settings, world="fake", allow_full=True)
    url = await proc2.start()
    try:
        teacher = TeacherBridgeClient(*tokens, transport=WebSocketTransport(url), config=session_config_for_tests(settings))
        await teacher.connect()
        snap = await teacher.wait_snapshot(timeout_s=3.0)
        assert snap.mode == "full" and any(e["name"] == "zombie" for e in snap.privileged["entities"])
        await teacher.close()
    finally:
        await proc2.stop()


@needs_node
def test_install_check_passes_here():
    assert check_bridge_installed(Settings()) == BRIDGE


@pytest.mark.untested_integration
@pytest.mark.skipif(not os.environ.get("RSG_TEST_LIVE_SERVER"), reason="needs a local offline-mode 1.16.1 server (RSG_TEST_LIVE_SERVER=host:port)")
async def test_live_server_smoke():  # pragma: no cover - untested_integration
    host, port = os.environ["RSG_TEST_LIVE_SERVER"].split(":")
    _, tokens = rehearsal_tokens()
    settings = Settings(bridge=BridgeConfig(server_host=host, server_port=int(port), bridge_port=8799))
    proc = BridgeProcess(*tokens, settings=settings)
    url = await proc.start()
    try:
        client = StateBridgeClient(*tokens, transport=WebSocketTransport(url), config=session_config_for_tests(settings))
        await client.connect()
        for _ in range(100):
            snap = await client.wait_snapshot(timeout_s=1.0)
            if snap.spawned:
                break
            await asyncio.sleep(0.1)
        assert snap.spawned and snap.f3.entities_loaded >= 1
        await client.close()
    finally:
        await proc.stop()


@needs_node
def test_bridge_denylists_match_the_core_input_policy():
    from rsg.core.input_policy import PAUSE_ONLY_CHORDS, RULESET_DENIED_CHORDS, RULESET_DENIED_WIDGETS

    script = "import('./lib/core.mjs').then(m => console.log(JSON.stringify({w: [...m.DENIED_WIDGETS], c: [...m.DENIED_CHORDS]})))"
    out = subprocess.run([NODE, "--input-type=module", "-e", script], cwd=BRIDGE, capture_output=True, text=True, timeout=60, check=True)
    import json

    lists = json.loads(out.stdout)
    assert set(lists["w"]) == set(RULESET_DENIED_WIDGETS)
    assert set(lists["c"]) == {c.value for c in RULESET_DENIED_CHORDS | PAUSE_ONLY_CHORDS}
