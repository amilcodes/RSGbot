"""The RCON client: wire format, login, fragmentation, capability tokens, secrets."""

import pytest

from rsg.core.config import Settings
from rsg.core.errors import CapabilityError, NotConfigured, PrivilegedChannelForbidden
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.validation.errors import RconAuthError, RconError
from rsg.validation.rcon import MAX_COMMAND_BYTES, RconClient, decode_packet, encode_packet
from rsg.validation.testing import FakeServer, MemoryRcon, validator_tokens


def client(server, tokens, password=None, **kw):
    return RconClient(*tokens, host="127.0.0.1", port=1, password=password or server.password, opener=MemoryRcon.opener(server, **kw))


def test_packet_roundtrip():
    pkt = encode_packet(7, 2, "time query daytime")
    assert int.from_bytes(pkt[:4], "little") == len(pkt) - 4
    assert decode_packet(pkt[4:]) == (7, 2, "time query daytime")
    with pytest.raises(RconError):
        decode_packet(b"\x00\x00")


async def test_login_and_command():
    _, tokens = validator_tokens()
    s = FakeServer()
    c = client(s, tokens)
    await c.connect()
    r = await c.command("/time query daytime")
    assert r.text == "The time is 1000" and r.ok and c.commands_sent == 1
    assert "pw" not in repr(c) and c.availability().availability.value == "available"
    await c.close()
    assert not c.connected


async def test_wrong_password_refused():
    _, tokens = validator_tokens()
    c = client(FakeServer(), tokens, password="nope")
    with pytest.raises(RconAuthError):
        await c.connect()
    assert not c.connected


async def test_fragmented_reply_is_reassembled():
    _, tokens = validator_tokens()
    s = FakeServer()
    long_text = "x" * 9000
    s.on_command(r"^say long$", lambda srv, m: long_text)
    c = client(s, tokens, fragment=4096)
    assert (await c.command("say long")).text == long_text


async def test_command_limits():
    _, tokens = validator_tokens()
    c = client(FakeServer(), tokens)
    with pytest.raises(RconError):
        await c.command("say " + "a" * MAX_COMMAND_BYTES)
    with pytest.raises(RconError):
        await c.command("say a\nsay b")


async def test_unreachable_server_is_rcon_error():
    _, tokens = validator_tokens()

    async def refuse(host, port):
        raise ConnectionRefusedError("no server")

    c = RconClient(*tokens, host="127.0.0.1", port=1, password="pw", opener=refuse)
    with pytest.raises(RconError):
        await c.connect()


def test_tokens_required():
    with pytest.raises(CapabilityError):
        RconClient(host="127.0.0.1", port=1, password="pw")
    rs = install_ruleset(Ruleset.ruleset_run(TimingTier.PAUSE))
    with pytest.raises(PrivilegedChannelForbidden):
        rs.require(Channel.RCON)


def test_rehearsal_agent_cannot_get_rcon():
    rs = Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT)
    with pytest.raises(PrivilegedChannelForbidden):
        rs.require(Channel.COMMANDS)


def test_password_comes_from_env_only():
    _, tokens = validator_tokens()
    with pytest.raises(NotConfigured) as exc:
        RconClient.from_settings(Settings(), *tokens, env={})
    assert "RSG_RCON_PASSWORD" in str(exc.value)
    c = RconClient.from_settings(Settings(), *tokens, env={"RSG_RCON_PASSWORD": "s3cret"})
    assert c.port == 25575 and "s3cret" not in repr(c)


def test_only_loopback_hosts():
    from rsg.validation.errors import RemoteRconRefused
    from rsg.validation.rcon import is_loopback_host

    _, tokens = validator_tokens()
    for host in ("127.0.0.1", "127.3.2.1", "::1", "[::1]", "localhost", "LOCALHOST"):
        assert is_loopback_host(host)
        RconClient(*tokens, host=host, port=1, password="pw")
    for host in ("192.168.1.5", "10.0.0.1", "example.com", "0.0.0.0", "h"):
        assert not is_loopback_host(host)
        with pytest.raises(RemoteRconRefused) as exc:
            RconClient(*tokens, host=host, port=1, password="pw")
        assert isinstance(exc.value, NotConfigured) and "loopback" in str(exc.value)


async def test_coalescing_server_drops_two_packets_in_one_read():
    """The 1.16.1 server closes the link when one read holds two packets; the client never sends two."""
    from rsg.validation.rcon import TYPE_COMMAND, TYPE_LOGIN, TYPE_SENTINEL

    s = FakeServer()
    t = MemoryRcon(s, coalesce=True)
    await t.write(encode_packet(1, TYPE_LOGIN, s.password))
    await t.read_exactly(4)  # the login is one packet: accepted
    await t.read_exactly(10)
    await t.write(encode_packet(2, TYPE_COMMAND, "time query daytime"))
    await t.write(encode_packet(3, TYPE_SENTINEL, ""))  # back to back: one server read
    with pytest.raises(ConnectionResetError):
        await t.read_exactly(4)
    assert t.closed and t.dropped_for_coalescing == 1
    # the production client waits for the first response before sending the sentinel
    _, tokens = validator_tokens()
    c = client(s, tokens, coalesce=True)
    for _ in range(20):
        assert (await c.command("time query daytime")).text == "The time is 1000"
    long_text = "y" * 9000
    s.on_command(r"^say long$", lambda srv, m: long_text)
    assert (await c.command("say long")).text == long_text  # fragments still reassembled
    assert c.commands_sent == 21
