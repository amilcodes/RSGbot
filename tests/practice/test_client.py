"""PracticeOracleClient against the in-process fake server (real loopback sockets)."""

import asyncio
import json

import pytest

from rsg.core.availability import Availability
from rsg.core.errors import CapabilityError, NotConfigured, PrivilegedChannelForbidden
from rsg.core.events import EventBus, MemorySink
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.practice import (
    PracticeBadRequest,
    PracticeConflict,
    PracticeDisconnected,
    PracticeNotEnabled,
    PracticeOracleClient,
    PracticeOracleError,
    PracticeProtocolError,
    PracticeTimeout,
)
from rsg.practice.config import PracticeClientConfig
from rsg.practice.events import PracticeSessionClosed, PracticeSessionOpened
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client, practice_rulesets


@pytest.fixture
def rs():
    r = practice_rulesets()["validation"]
    install_ruleset(r)
    return r


@pytest.fixture
async def server():
    async with FakePracticeServer() as srv:
        yield srv


async def test_connect_hello_and_state(rs, server):
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    c = make_client(server, *client_tokens(rs, Channel.COMMANDS), publish=bus.publish)
    hello = await c.connect()
    assert hello.protocol == 1 and hello.minecraft_version == "1.16.1" and hello.session == c.session_id
    assert server.hellos[0]["token"] == "<redacted>" and server.hellos[0]["role"] == "validator"
    assert await c.connect() is hello  # idempotent
    p = await c.state_player()
    assert p is not None and p["name"] == "Dev" and p["health"] == 20.0
    assert (await c.state_entities()) == []
    assert [s["kind"] for s in await c.state_structures(kinds=["fortress"])] == ["fortress"]
    assert (await c.eye_target([1.0, 2.0, 3.0]))["from"] == [1.0, 2.0, 3.0]
    assert (await c.dragon())["end_loaded"] is False
    assert (await c.ping(x=1))["echo"] == {"x": 1}
    assert c.availability().availability is Availability.AVAILABLE
    await c.close()
    assert not c.connected
    assert [type(e) for e in sink.events] == [PracticeSessionOpened, PracticeSessionClosed]
    assert sink.events[0].granted == ["commands", "mineflayer_state_full"]
    assert server.token not in repr(c)


async def test_auto_connect_and_call_signatures(rs, server):
    c = make_client(server, *client_tokens(rs))
    # eval caller style: call(op, **args); training session style: call(op, args)
    w = await c.call("state.world")
    assert w["level_name"] == "practice"
    st = await c.call("state.structures", {"kinds": ["stronghold"]})
    assert st["structures"][0]["kind"] == "stronghold"
    eye = await c.call("state.eye_target", **{"from": [0, 70, 0]})
    assert eye["from"] == [0, 70, 0]
    await c.close()


async def test_seed_redacted_without_seed_token(rs, server):
    plain = make_client(server, *client_tokens(rs))
    seeded = make_client(server, *client_tokens(rs, Channel.SEED))
    assert (await plain.state_world())["seed"] is None
    assert (await plain.snapshot())["world"]["seed"] is None
    assert plain.stats.redacted_seeds == 2
    assert (await seeded.state_world())["seed"] == 123456789
    await plain.close()
    await seeded.close()


async def test_privileged_ops_refused_before_the_socket(rs, server):
    c = make_client(server, *client_tokens(rs))  # STATE_FULL only
    await c.connect()
    before = len(server.requests)
    with pytest.raises(PrivilegedChannelForbidden):
        await c.world_command("/kill @e")
    with pytest.raises(PrivilegedChannelForbidden):
        await c.request("scenario.start", {"id": "fortress.blaze_bunker"})
    with pytest.raises(PrivilegedChannelForbidden):
        await c.request("tick.freeze")
    with pytest.raises(PrivilegedChannelForbidden):
        await c.request("labels.configure", {"every_n_frames": 2})
    with pytest.raises(PrivilegedChannelForbidden):
        await c.subscribe(["labels"])
    with pytest.raises(PrivilegedChannelForbidden):
        await c.subscribe(["events"], {"tick": ["stepped"]})
    with pytest.raises(PrivilegedChannelForbidden):
        await c.request("mystery.op")  # unknown ops need COMMANDS
    assert len(server.requests) == before  # nothing reached the mod
    assert server.commands == []
    await c.close()


async def test_grant_rules(rs):
    c = PracticeOracleClient(*client_tokens(rs))
    assert not c.holds(Channel.COMMANDS)
    c.grant(rs.require(Channel.COMMANDS))
    assert c.holds(Channel.COMMANDS) and Channel.COMMANDS in c.granted
    with pytest.raises(PrivilegedChannelForbidden):
        c.grant(rs.require(Channel.RCON))  # the client is no carrier for unrelated privileges
    with pytest.raises(PrivilegedChannelForbidden):
        c.grant("token")  # type: ignore[arg-type]
    foreign = Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, run_id="other").require(Channel.TEACHER_LABELS)
    with pytest.raises(CapabilityError):
        c.grant(foreign)


def test_validator_cannot_hold_labels_or_stepping(rs):
    with pytest.raises(PrivilegedChannelForbidden):
        rs.require(Channel.TEACHER_LABELS)
    with pytest.raises(PrivilegedChannelForbidden):
        rs.require(Channel.SYNC_STEPPING)


def test_construction_needs_state_full_and_is_impossible_in_ruleset_runs():
    with pytest.raises(CapabilityError):
        PracticeOracleClient()
    agent = Ruleset.ruleset_run()
    install_ruleset(agent)
    with pytest.raises(PrivilegedChannelForbidden):
        agent.require(Channel.MINEFLAYER_STATE_FULL)
    teacher_token = Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER).require(Channel.MINEFLAYER_STATE_FULL)
    with pytest.raises(CapabilityError):
        PracticeOracleClient(teacher_token)  # minted for another ruleset than the installed one


async def test_wrong_token_is_not_configured(rs, server):
    c = PracticeOracleClient(*client_tokens(rs), config=server.client_config(), env={"RSG_PRACTICE_TOKEN": "0" * 64})
    with pytest.raises(PracticeNotEnabled) as ei:
        await c.connect()
    assert ei.value.code == "unauthorized"
    assert not c.connected
    assert c.availability().availability is Availability.UNAVAILABLE


async def test_missing_token_is_not_configured(rs, server):
    c = PracticeOracleClient(*client_tokens(rs), config=server.client_config(), env={})
    assert c.availability().availability is Availability.NOT_CONFIGURED
    with pytest.raises(NotConfigured):
        await c.connect()


async def test_protocol_and_version_mismatch(rs):
    async with FakePracticeServer(protocol=2) as srv:
        c = make_client(srv, *client_tokens(rs))
        with pytest.raises(PracticeNotEnabled) as ei:
            await c.connect()
        assert ei.value.code == "protocol_mismatch"
    async with FakePracticeServer(minecraft_version="1.16.5") as srv:
        c = make_client(srv, *client_tokens(rs))
        with pytest.raises(PracticeNotEnabled) as ei2:
            await c.connect()
        assert ei2.value.code == "version_mismatch"
        assert not c.connected


async def test_refuses_a_session_while_the_ruleset_sentinel_exists(rs):
    async with FakePracticeServer(gates={"read": "ruleset_run", "mutate": "ruleset_run", "tick": "ruleset_run"}) as srv:
        c = make_client(srv, *client_tokens(rs))
        with pytest.raises(PracticeNotEnabled) as ei:
            await c.connect()
        assert ei.value.code == "ruleset_run"
        assert not c.connected


async def test_not_running_is_not_configured(rs):
    srv = FakePracticeServer()
    port = await srv.start()
    await srv.stop()  # nothing listens on that port any more
    c = PracticeOracleClient(*client_tokens(rs), config=PracticeClientConfig(port=port, connect_timeout_s=2.0), env=srv.env())
    with pytest.raises(PracticeNotEnabled) as ei:
        await c.connect()
    assert ei.value.code == "not_running"
    assert isinstance(ei.value, NotConfigured)


async def test_busy_when_too_many_sessions(rs):
    async with FakePracticeServer(max_clients=1) as srv:
        a = make_client(srv, *client_tokens(rs))
        b = make_client(srv, *client_tokens(rs))
        await a.connect()
        with pytest.raises(PracticeOracleError) as ei:
            await b.connect()
        assert ei.value.code == "busy" and not b.connected
        await a.close()


async def test_hello_timeout(rs):
    async def silent(reader, writer):
        await reader.read()  # never answers the hello; returns when the client hangs up
        writer.close()

    srv = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    c = PracticeOracleClient(*client_tokens(rs), config=PracticeClientConfig(port=port, hello_timeout_s=0.2), env={"RSG_PRACTICE_TOKEN": "a" * 64})
    with pytest.raises(PracticeTimeout) as ei:
        await c.connect()
    assert ei.value.code == "client_timeout"
    srv.close()
    await srv.wait_closed()


async def test_gate_refusals_map_to_not_configured(rs):
    async with FakePracticeServer(gates={"mutate": "cheats_disabled"}) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        with pytest.raises(PracticeNotEnabled) as ei:
            await c.world_command("/time set day")
        assert ei.value.code == "cheats_disabled" and "Allow Cheats" in str(ei.value)
        assert c.availability().availability is Availability.DEGRADED
        assert (await c.state_world())["level_name"] == "practice"  # reads still work
        await c.close()


async def test_error_responses(rs, server):
    c = make_client(server, *client_tokens(rs, Channel.COMMANDS))
    with pytest.raises(PracticeBadRequest):
        await c.request("scenario.start", {"id": "no.such"})
    with pytest.raises(PracticeConflict):
        await c.request("validate.abort")
    server.world.world = None
    with pytest.raises(Exception) as ei:
        await c.state_world()
    assert getattr(ei.value, "code", None) == "no_world"
    await c.close()


async def test_pipelining_out_of_order(rs, server):
    server.response_delays["state.world"] = 0.2
    c = make_client(server, *client_tokens(rs))
    await c.connect()
    order: list[str] = []

    async def go(op):
        await c.request(op)
        order.append(op)

    await asyncio.gather(go("state.world"), go("state.dragon"), go("ping"))
    assert order[-1] == "state.world"  # the slow reply came last, matched by id
    await c.close()


async def test_client_timeout_and_late_response(rs, server):
    server.response_delays["state.dragon"] = 0.3
    c = make_client(server, *client_tokens(rs))
    with pytest.raises(PracticeTimeout) as ei:
        await c.request("state.dragon", timeout_s=0.05)
    assert ei.value.code == "client_timeout"
    await asyncio.sleep(0.4)
    assert c.stats.late_responses == 1
    assert (await c.ping())["pong"] is True  # the session survives
    await c.close()


async def test_progress_frames(rs, server):
    c = make_client(server, *client_tokens(rs, Channel.COMMANDS))
    seen: list[dict] = []
    res = await c.request("validate.run", {"experiment": "v14_boat_fall", "wait": True}, on_progress=seen.append)
    assert res["result"]["schema"] == "rsg-practice/validation-result@1"
    assert [p["samples"] for p in seen] == [1, 2, 3]
    await c.close()


async def test_oversize_request_rejected_locally(rs, server):
    c = make_client(server, *client_tokens(rs), mod_max_line_bytes=4096)
    await c.connect()
    with pytest.raises(PracticeBadRequest):
        await c.ping(blob="x" * 5000)
    assert (await c.ping())["pong"]  # session intact: nothing oversize was sent
    await c.close()


async def test_subscribe_filters_order_and_close(rs, server):
    c = make_client(server, *client_tokens(rs))
    subscribed = await c.subscribe(["events"], {"events": ["death"]})
    assert subscribed == ["events"]
    server.publish_event("damage", {"health_lost": 2.0})
    server.publish_event("death", {"cause": "lava", "player": {"uuid": "u", "name": "Dev"}})
    server.publish_event("death", {"cause": "fall"})
    m1 = await c.next_push("events", timeout_s=1)
    m2 = await c.next_push("events", timeout_s=1)
    assert [m1["data"]["cause"], m2["data"]["cause"]] == ["lava", "fall"]
    with pytest.raises(TimeoutError):
        await c.next_push("events", timeout_s=0.05)
    assert c.channel_stats("events")["received"] == 2 and c.channel_stats("events")["gaps"] == 0
    await server.drop_all()
    assert await c.next_push("events", timeout_s=1) is None  # closed -> None
    assert await c.next_push("events", timeout_s=1) is None
    assert c.channel_stats("events")["received"] == 2


async def test_iter_events_typed(rs, server):
    c = make_client(server, *client_tokens(rs))
    got = []

    async def consume():
        async for ev in c.iter_events(["advancement"]):
            got.append(ev)
            if len(got) == 2:
                return

    task = asyncio.create_task(consume())
    for _ in range(50):
        if "events" in c.subscribed:
            break
        await asyncio.sleep(0.01)
    server.publish_event("advancement", {"id": "minecraft:story/enter_the_nether", "player": {"uuid": "u1", "name": "Dev"}})
    server.publish_event("chat", {"text": "hi"})
    server.publish_event("advancement", {"id": "minecraft:end/root"})
    await asyncio.wait_for(task, 2)
    assert [e.data["id"] for e in got] == ["minecraft:story/enter_the_nether", "minecraft:end/root"]
    assert got[0].player_uuid == "u1" and got[1].seq > got[0].seq
    await c.close()


async def test_labels_drop_oldest_when_the_consumer_falls_behind(server):
    teacher = practice_rulesets()["teacher"]
    install_ruleset(teacher)
    c = make_client(server, *client_tokens(teacher, Channel.TEACHER_LABELS), label_queue_size=3)
    await c.subscribe(["labels"])
    for f in range(10):
        server.publish_labels(f, dropped=2 if f == 9 else 0)
    await c.wait_push("labels", lambda m: m["frame"] == 9, timeout_s=1)
    msgs = [await c.next_push("labels", timeout_s=1) for _ in range(3)]
    assert [m["frame"] for m in msgs] == [7, 8, 9]
    # the 7 frames dropped here are reported on the next delivered frame, the mod's 2 on frame 9
    assert [m["dropped"] for m in msgs] == [7, 0, 2]
    st = c.channel_stats("labels")
    assert st["client_dropped"] == 7 and st["server_dropped"] == 2
    assert c.stats.label_drops_client == 7 and c.stats.label_drops_server == 2
    await c.close()


async def test_label_source_counts_client_and_server_drops(server):
    from rsg.practice.training import practice_label_source
    from rsg.training.label_source import collect
    from rsg.training.testing import practice_label_message

    teacher = practice_rulesets()["teacher"]
    install_ruleset(teacher)
    (state_full,) = client_tokens(teacher)
    c = make_client(server, state_full, label_queue_size=3)
    src = practice_label_source(c, teacher.require(Channel.TEACHER_LABELS))
    await src.start()
    for f in range(10):
        server.publish("labels", practice_label_message(f, dropped=2 if f == 9 else 0))
    await c.wait_push("labels", lambda m: m["frame"] == 9, timeout_s=1)
    frames = await collect(src, limit=3, timeout_s=1)
    assert [f.frame for f in frames] == [7, 8, 9]
    assert src.dropped_total == 9  # 7 dropped by the client + 2 by the mod
    await src.close()
    await c.close()


async def test_event_overflow_is_reported_not_silent(rs, server):
    c = make_client(server, *client_tokens(rs), event_queue_size=16)
    await c.subscribe(["events"])
    for i in range(20):
        server.publish_event("damage", {"i": i})
    await c.wait_push("events", lambda m: m["data"].get("i") == 19, timeout_s=1)
    with pytest.raises(PracticeProtocolError) as ei:
        await c.next_push("events", timeout_s=1)
    assert ei.value.code == "client_overflow"
    assert (await c.next_push("events", timeout_s=1))["data"]["i"] == 0  # queued ones still arrive
    assert c.stats.push_overflows["events"] == 4
    await c.close()


async def test_unqueued_channel_keeps_history_for_waiters(rs, server):
    c = make_client(server, *client_tokens(rs))
    await c.subscribe(["scenario"], queue=False)
    server.publish("scenario", {"kind": "scenario_started", "record": {"run_id": "a"}})
    await asyncio.sleep(0.05)
    m = await c.wait_push("scenario", lambda m: m["kind"] == "scenario_started", timeout_s=1)
    assert m["record"]["run_id"] == "a"  # from history: it arrived before the wait
    with pytest.raises(PracticeTimeout):
        await c.wait_push("scenario", lambda m: m["kind"] == "scenario_finished", timeout_s=0.05)
    await c.close()


async def test_listeners(rs, server):
    c = make_client(server, *client_tokens(rs))
    seen: list[dict] = []
    remove = c.add_listener("validate", seen.append)
    c.add_listener("validate", lambda m: 1 / 0)  # a broken listener does not break the session
    await c.subscribe(["validate"], queue=False)
    server.publish("validate", {"kind": "validate_started", "run_id": "x"})
    await c.wait_push("validate", lambda m: True, timeout_s=1)
    remove()
    server.publish("validate", {"kind": "validate_started", "run_id": "y"})
    await c.wait_push("validate", lambda m: m["run_id"] == "y", timeout_s=1)
    assert [m["run_id"] for m in seen] == ["x"]
    await c.close()


async def test_sequence_gap_detected(rs, server):
    c = make_client(server, *client_tokens(rs))
    await c.subscribe(["events"])
    server.send_raw(json.dumps({"type": "push", "ch": "events", "seq": 1, "msg": {"seq": 1, "event": "a", "data": {}}}))
    server.send_raw(json.dumps({"type": "push", "ch": "events", "seq": 4, "msg": {"seq": 2, "event": "b", "data": {}}}))
    await c.next_push("events", timeout_s=1)
    await c.next_push("events", timeout_s=1)
    assert c.stats.seq_gaps == {"events": 2}
    await c.close()


async def test_malformed_frame_closes_and_fails_pending(rs, server):
    server.response_delays["state.dragon"] = 0.3
    c = make_client(server, *client_tokens(rs))
    await c.connect()
    pending = asyncio.create_task(c.dragon())
    await asyncio.sleep(0.05)
    server.send_raw("this is not json")
    with pytest.raises(PracticeProtocolError):
        await pending
    assert not c.connected


async def test_session_error_frame_fails_pending(rs, server):
    server.response_delays["state.world"] = 0.3
    c = make_client(server, *client_tokens(rs))
    await c.connect()
    pending = asyncio.create_task(c.state_world())
    await asyncio.sleep(0.05)
    server.fail_session("slow_consumer", "send queue overflow")
    with pytest.raises(PracticeDisconnected) as ei:
        await pending
    assert ei.value.code == "slow_consumer"
    assert c.stats.session_errors == [("slow_consumer", "send queue overflow")]


async def test_non_fatal_session_error_is_recorded(rs, server):
    c = make_client(server, *client_tokens(rs))
    await c.connect()
    server.send_raw(json.dumps({"type": "error", "code": "internal", "message": "handler crashed"}))
    server.send_raw(json.dumps({"type": "telemetry", "x": 1}))  # unknown frame types are ignored
    assert (await c.ping())["pong"]
    assert c.stats.session_errors == [("internal", "handler crashed")]
    await c.close()


async def test_disconnect_fails_pending_and_reconnect_resubscribes(rs, server):
    server.response_delays["state.world"] = 0.5
    c = make_client(server, *client_tokens(rs))
    await c.subscribe(["events"], {"events": ["death"]})
    pending = asyncio.create_task(c.state_world())
    await asyncio.sleep(0.05)
    await server.drop_all()
    with pytest.raises(PracticeDisconnected):
        await pending
    assert not c.connected
    server.response_delays.clear()
    await c.connect()  # new session, subscriptions restored with their filters
    assert c.stats.sessions == 2
    assert server.requests[-1][1] == "subscribe"
    assert server.requests[-1][2] == {"channels": ["events"], "filter": {"events": ["death"]}}
    server.publish_event("damage", {})
    server.publish_event("death", {"cause": "void"})
    assert (await c.next_push("events", timeout_s=1))["data"]["cause"] == "void"
    await c.close()


async def test_auto_connect_off(rs, server):
    c = make_client(server, *client_tokens(rs), auto_connect=False)
    with pytest.raises(PracticeDisconnected):
        await c.ping()
    await c.connect()
    assert (await c.ping())["pong"]
    await c.close()
    await c.close()  # idempotent


async def test_hello_and_session_ops_cannot_be_sent_directly(rs, server):
    c = make_client(server, *client_tokens(rs))
    with pytest.raises(PracticeBadRequest):
        await c.request("hello", {"token": "x"})
    with pytest.raises(PracticeBadRequest):
        await c.request("subscribe", {"channels": []})
    res = await c.call("unsubscribe", {"channels": ["events"]})
    assert res["subscribed"] == []
    await c.close()


async def test_clock_sync(rs, server):
    ticks = iter([1_000, 1_500])
    c = PracticeOracleClient(*client_tokens(rs), config=server.client_config(), env=server.env(), now_ns=lambda: next(ticks))
    r = await c.clock_sync()
    assert r.t0_ns == 1_000 and r.t1_ns == 1_500 and r.rtt_ns == 500
    assert r.offset_ns == r.remote_mono_ns - 1_250
    assert r.frame == 50_000 and r.server_tick == 1234
    await c.close()


async def test_world_command_result(rs, server):
    c = make_client(server, *client_tokens(rs, Channel.COMMANDS))
    res = await c.world_command("/time set day", as_player="Dev")
    assert res.result == 1 and res.text == "Executed /time set day"
    assert server.commands == ["/time set day"]
    # OracleOps.worldCommand reads the target from "player" and as_player as a JSON boolean
    sent = [a for _, op, a in server.requests if op == "world.command"][-1]
    assert sent == {"command": "/time set day", "player": "Dev", "as_player": True}
    assert server.command_args[-1]["source"] == "Dev"
    await c.world_command("/weather clear", as_player=False)
    assert [a for _, op, a in server.requests if op == "world.command"][-1]["as_player"] is False
    assert server.command_args[-1]["source"] == "server"
    with pytest.raises(PracticeBadRequest):  # the mod (and the fake) reject a non-boolean as_player
        await c.call("world.command", command="/time set day", as_player="Dev")
    with pytest.raises(PracticeBadRequest):
        await c.world_command("/say a\n/kill @a")
    await c.close()


@pytest.mark.parametrize(
    "command",
    [
        "/rsgp tick freeze",
        "rsgp tick step 5",
        "/execute as @p run rsgp tick step 5",
        "execute as run run rsgp tick unfreeze",  # an entity named "run" cannot hide the inner command
        "/rsgp labels once",
        "seed",
        "/execute at @s run seed",
        "function practice:freeze",
        "schedule function practice:freeze 1t",
        "/rsgp somethingnew",
    ],
)
async def test_world_command_cannot_bypass_the_per_op_channels(rs, server, command):
    c = make_client(server, *client_tokens(rs, Channel.COMMANDS))  # VALIDATOR: COMMANDS, never SYNC_STEPPING
    with pytest.raises(PrivilegedChannelForbidden):
        await c.world_command(command)
    with pytest.raises(PrivilegedChannelForbidden):
        await c.call("world.command", command=command)
    assert server.commands == [] and not any(op == "world.command" for _, op, _ in server.requests)
    await c.close()


async def test_world_command_allows_what_commands_covers(rs, server):
    c = make_client(server, *client_tokens(rs, Channel.COMMANDS))
    for cmd in ("/rsgp tick status", "/rsgp scenario list", "/rsgp validate list", "/rsgp oracle status", "/time set day", "execute as @p run say hi"):
        await c.world_command(cmd)
    assert len(server.commands) == 6
    await c.close()


async def test_seed_text_is_redacted_without_a_seed_token(server):
    teacher = practice_rulesets()["teacher"]
    install_ruleset(teacher)
    c = make_client(server, *client_tokens(teacher, Channel.COMMANDS))  # TEACHER: COMMANDS, no SEED
    with pytest.raises(PrivilegedChannelForbidden, match="seed"):
        await c.world_command("seed")
    server.handlers["world.command"] = lambda ctx, a: {"result": 1, "feedback": ["Seed: [123456789]"]}
    res = await c.world_command("/say what is the seed")
    assert res.feedback == ("Seed: [<redacted>]",)
    await c.subscribe(["events"])
    server.publish_event("chat", {"text": "Seed: [-42]", "key": "commands.seed.success", "overlay": False})
    msg = await c.next_push("events", timeout_s=1)
    assert msg["data"]["text"] == "Seed: [<redacted>]" and "-42" not in json.dumps(msg)
    assert c.stats.redacted_seeds == 2
    await c.close()


async def test_seed_text_kept_with_a_seed_token(rs, server):
    c = make_client(server, *client_tokens(rs, Channel.COMMANDS, Channel.SEED))
    await c.world_command("seed")
    server.handlers["world.command"] = lambda ctx, a: {"result": 1, "feedback": ["Seed: [123456789]"]}
    assert (await c.world_command("seed")).feedback == ("Seed: [123456789]",)
    await c.close()


async def test_first_push_with_a_late_seq_is_a_gap(rs, server):
    c = make_client(server, *client_tokens(rs))
    await c.subscribe(["events"])
    server.send_raw(json.dumps({"type": "push", "ch": "events", "seq": 3, "msg": {"seq": 1, "event": "a", "data": {}}}))
    await c.next_push("events", timeout_s=1)
    assert c.stats.seq_gaps == {"events": 2} and c.channel_stats("events")["gaps"] == 2
    await c.close()


async def test_read_gate_configuration_is_not_configured(rs):
    async with FakePracticeServer(gates={"read": "dev_mode_off"}) as srv:
        c = make_client(srv, *client_tokens(rs))
        await c.connect()
        r = c.availability()
        assert r.availability is Availability.NOT_CONFIGURED and "dev_mode" in (r.enable_hint or "")
        await c.close()
    async with FakePracticeServer(gates={"read": "no_world"}) as srv:
        c = make_client(srv, *client_tokens(rs))
        await c.connect()
        assert c.availability().availability is Availability.UNAVAILABLE
        await c.close()


async def test_ruleset_sentinel_mid_session_is_fatal_and_latched(rs, server):
    c = make_client(server, *client_tokens(rs))
    await c.connect()
    server.response_delays["state.dragon"] = 0.5
    pending = asyncio.create_task(c.dragon())
    await asyncio.sleep(0.05)
    server.ruleset_sentinel()
    with pytest.raises(PracticeNotEnabled) as ei:
        await asyncio.wait_for(pending, 2)
    assert ei.value.code == "ruleset_run" and isinstance(ei.value, NotConfigured)
    hellos = len(server.hellos)
    with pytest.raises(PracticeNotEnabled) as again:
        await c.connect()
    assert again.value.code == "ruleset_run" and len(server.hellos) == hellos  # no socket opened
    r = c.availability()
    assert r.availability is Availability.NOT_CONFIGURED and c.ruleset_refused
    server.gates.update({"read": None, "mutate": None, "tick": "tick_disabled"})
    c.clear_ruleset_refusal()
    await c.connect()
    assert c.connected
    await c.close()


async def test_context_manager(rs, server):
    async with make_client(server, *client_tokens(rs)) as c:
        assert c.connected and c.availability().availability is Availability.AVAILABLE
        assert (await c.status())["mod_version"] == "0.1.0-fake"
        assert len(await c.ops_list()) > 30
    assert not c.connected
    assert c.availability().availability is Availability.UNTESTED


def test_readings_are_privileged(rs):
    from rsg.core.observation import ReadingStatus
    from rsg.core.provenance import Provenance
    from rsg.core.ruleset import provenance_allowed

    c = PracticeOracleClient(*client_tokens(rs))
    r = c.reading({"health": 20.0}, tick=5600)
    assert r.provenance is Provenance.PRIVILEGED and r.status is ReadingStatus.OK and r.stamp.tick == 5600
    u = c.reading(None)
    assert u.status is ReadingStatus.UNKNOWN and u.value is None
    assert not provenance_allowed(RunMode.RULESET_PAUSE, r.provenance) and not provenance_allowed(RunMode.REHEARSAL, r.provenance)
