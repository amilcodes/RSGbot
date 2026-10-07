"""StateBridgeClient against the in-process FakeBridge: protocol, errors, refusal."""

import asyncio

import pytest

from rsg.core.availability import Availability
from rsg.core.errors import ContractViolation, InputDenied, NotConfigured, PrivilegedChannelForbidden, Unavailable
from rsg.bodies.state.client import BridgeActionFailed, StateBridgeClient, TeacherBridgeClient, map_bridge_error
from rsg.bodies.state.fake_bridge import FakeBridge
from rsg.bodies.state.protocol import PROTOCOL_VERSION, RpcErrorCode, WireSnapshot
from rsg.bodies.state.testing import rehearsal_tokens, session_config_for_tests, teacher_tokens, wire_snapshot
from rsg.bodies.state.transport import MemoryTransport


async def _client(fake: FakeBridge | None = None, *, pull: bool = True, **kw) -> tuple[StateBridgeClient, FakeBridge]:
    _, tokens = rehearsal_tokens()
    fake = fake or FakeBridge()
    c = StateBridgeClient(*tokens, transport=MemoryTransport(fake), config=session_config_for_tests(), **kw)
    await c.connect()
    if pull:
        await c.pull_snapshot()
    return c, fake


async def test_hello_subscribe_and_stream():
    c, fake = await _client(pull=False)
    assert c.hello_result.protocol == PROTOCOL_VERSION and c.hello_result.mode == "los"
    assert fake.calls[0][0] == "hello" and fake.calls[0][1]["config"]["camera"]["fov_deg"] == 110  # the profile default (Quake Pro)
    assert c.latest is None, "like the real bridge, the stream starts with the next tick"
    fake.advance(1)
    await asyncio.sleep(0)
    assert c.latest is not None and c.latest.mode == "los"
    seq = c.latest.seq
    fake.advance(3)
    await asyncio.sleep(0)
    assert c.latest.seq == seq + 3
    snap = await c.wait_snapshot(after_seq=c.latest.seq - 1)
    assert isinstance(snap, WireSnapshot)
    assert c.availability().availability is Availability.DEGRADED  # fake world, not a real bot
    await c.close()
    assert not c.connected


async def test_wait_snapshot_falls_back_to_a_pull():
    c, fake = await _client()
    fake.streaming = False
    snap = await c.wait_snapshot(after_seq=c.latest.seq, timeout_s=0.05)
    assert snap.seq == c.latest.seq
    assert fake.calls[-1][0] == "snapshot"


@pytest.mark.parametrize(
    ("code", "method", "exc"),
    [
        (RpcErrorCode.NOT_CONFIGURED, "freeze", NotConfigured),
        (RpcErrorCode.NOT_READY, "move", Unavailable),
        (RpcErrorCode.FORBIDDEN, "hello", PrivilegedChannelForbidden),
        (RpcErrorCode.FORBIDDEN, "click_widget", InputDenied),
        (RpcErrorCode.INVALID_PARAMS, "move", ContractViolation),
        (RpcErrorCode.ACTION_FAILED, "window_click", BridgeActionFailed),
        (RpcErrorCode.BUSY, "attack", BridgeActionFailed),
    ],
)
def test_error_mapping(code, method, exc):
    assert isinstance(map_bridge_error(method, int(code), "x"), exc)


async def test_bridge_errors_surface_as_core_exceptions():
    c, fake = await _client()
    fake.fail_next("move", RpcErrorCode.ACTION_FAILED, "blocked")
    with pytest.raises(BridgeActionFailed):
        await c.call("move", controls={"forward": True}, ticks=2)
    with pytest.raises(ContractViolation):
        await c.call("teleport")
    fake.supports_freeze = False
    with pytest.raises(NotConfigured):
        await c.call("freeze", frozen=True)


async def test_full_session_needs_bridge_permission_and_full_token():
    _, tokens = teacher_tokens()
    t = TeacherBridgeClient(*tokens, transport=MemoryTransport(FakeBridge(allow_full=False)), config=session_config_for_tests())
    with pytest.raises(PrivilegedChannelForbidden):
        await t.connect()
    assert not t.connected and t._reader is None, "a refused hello leaves nothing running"
    t2 = TeacherBridgeClient(*tokens, transport=MemoryTransport(FakeBridge(allow_full=True)), config=session_config_for_tests())
    await t2.connect()
    await t2.pull_snapshot()
    labels = t2.privileged_labels()
    assert labels is not None and any(e["name"] == "zombie" for e in labels["entities"])


async def test_los_client_refuses_privileged_snapshots():
    c, fake = await _client()
    leaked = WireSnapshot.model_validate(wire_snapshot(seq=10_000, privileged={"saturation": 5}))
    assert c.refusal(leaked) == "privileged"
    assert not c.accept_snapshot(leaked)
    fake.leak_privileged = True
    with pytest.raises(PrivilegedChannelForbidden):
        await c.pull_snapshot()
    assert c.latest.privileged is None


async def test_old_or_wrong_version_snapshots_are_ignored():
    c, _ = await _client()
    cur = c.latest.seq
    assert not c.accept_snapshot(WireSnapshot.model_validate(wire_snapshot(seq=cur)))
    assert not c.accept_snapshot(WireSnapshot.model_validate(wire_snapshot(seq=cur + 1, v=99)))
    assert c.rejected_snapshots == 1
    c._on_notification("snapshot", {"v": 1, "garbage": True})
    assert c.rejected_snapshots == 2


async def test_failed_hello_closes_the_transport_and_a_retry_starts_clean():
    _, tokens = rehearsal_tokens()
    fake = FakeBridge()
    transport = MemoryTransport(fake)
    c = StateBridgeClient(*tokens, transport=transport, config=session_config_for_tests())
    fake.fail_next("hello", RpcErrorCode.FORBIDDEN, "session refused")
    with pytest.raises(PrivilegedChannelForbidden):
        await c.connect()
    assert not c.connected and c._reader is None and c.hello_result is None
    assert fake.session is None and fake._out is None, "the bridge-side session slot is free again"
    await c.connect()  # the retry works on the same object
    assert c.connected and c.hello_result is not None
    await c.close()


async def test_connection_loss_fails_pending_and_later_calls():
    c, fake = await _client()
    fake.drop_connection()
    await asyncio.sleep(0)
    assert not c.connected
    with pytest.raises(Unavailable):
        await c.call("status")
    assert c.availability().availability is Availability.UNAVAILABLE


async def test_request_timeout_is_unavailable():
    class Silent(FakeBridge):
        async def handle(self, text: str) -> None:  # swallows requests after hello
            if '"hello"' in text or '"subscribe"' in text:
                await super().handle(text)

    c, _ = await _client(Silent(), pull=False, request_timeout_s=0.05)
    with pytest.raises(Unavailable):
        await c.call("status")


async def test_snapshot_listeners_get_every_accepted_snapshot():
    c, fake = await _client()
    got = []
    c.add_listener(got.append)
    fake.advance(2)
    await asyncio.sleep(0)
    assert len(got) == 2
    c.remove_listener(got.append)
    fake.advance(1)
    await asyncio.sleep(0)
    assert len(got) == 2
