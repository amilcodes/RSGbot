"""Source RCON client for the 1.16.1 validation server (VALIDATION role only).

Wire format (Valve Source RCON, as implemented by Minecraft's ``RconClient``): every packet is
``int32 length | int32 request id | int32 type | body | 0x00 0x00`` (little endian), where
``length`` counts everything after itself. Types: ``3`` login, ``2`` command (and the login
reply), ``0`` response value. A wrong password is answered with request id ``-1``.

Minecraft splits long feedback into several response packets and has no end marker, so after
each command the client sends one packet of an unknown type; the server answers it with
``Unknown request <hex>`` under the sentinel's id, which closes the response. The sentinel is
sent only after the first response packet of the command has arrived: the 1.16.1 server reads
up to 1460 bytes per socket read and drops the connection when a read holds more than one
packet, so two requests must never be in flight together. All fragments of one response are
written before the server reads the next request, so the sentinel's reply still comes last.
Commands longer than :data:`MAX_COMMAND_BYTES` are refused locally (the server would drop them).

Only loopback hosts are accepted (``127.0.0.0/8``, ``::1``, ``localhost``): RCON sends the
password and every operator command in clear text, and the validation server is local by design.

The client is a :class:`~rsg.core.ruleset.PrivilegedAdapter` that needs ``RCON`` and
``COMMANDS`` tokens; only the VALIDATION validator, the TEACHER and the rehearsal evaluator
hold both, and the import guard keeps this module out of every ruleset AGENT process. The
password is read from the environment variable named by ``bridge.rcon_password_env`` and is
never logged or stored in reprs.
"""

from __future__ import annotations

import asyncio
import ipaddress
import itertools
import struct
from typing import Awaitable, Callable, ClassVar, Mapping, Protocol

from rsg.core.availability import Availability, HealthReport
from rsg.core.config import Settings
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter

from .commands import CommandReply
from .errors import RconAuthError, RconError, RemoteRconRefused

TYPE_RESPONSE = 0
TYPE_COMMAND = 2
TYPE_AUTH_RESPONSE = 2
TYPE_LOGIN = 3
TYPE_SENTINEL = 200
"""An unknown packet type: Minecraft answers it with ``Unknown request c8`` (end-of-response marker)."""

MAX_COMMAND_BYTES = 1446
"""Largest command payload the 1.16.1 server accepts in one packet."""

MAX_PACKET_BYTES = 4096 + 14
"""Largest packet the server sends (4096-byte body fragments plus header and padding)."""

LOOPBACK_NAMES = frozenset({"localhost", "localhost."})


def is_loopback_host(host: str) -> bool:
    """Whether ``host`` names this machine: ``localhost`` or a loopback IP literal (no DNS lookup)."""
    h = host.strip().lower()
    if h in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(h.strip("[]")).is_loopback
    except ValueError:
        return False


def encode_packet(request_id: int, ptype: int, body: str) -> bytes:
    """One packet including its length prefix."""
    rest = struct.pack("<ii", request_id, ptype) + body.encode("utf-8") + b"\x00\x00"
    return struct.pack("<i", len(rest)) + rest


def decode_packet(data: bytes) -> tuple[int, int, str]:
    """Decode one packet *without* its 4-byte length prefix: ``(request_id, type, body)``."""
    if len(data) < 10:
        raise RconError(f"RCON packet too short ({len(data)} bytes)")
    request_id, ptype = struct.unpack("<ii", data[:8])
    body = data[8:]
    if body.endswith(b"\x00\x00"):
        body = body[:-2]
    elif body.endswith(b"\x00"):
        body = body[:-1]
    return request_id, ptype, body.decode("utf-8", errors="replace")


class RconTransport(Protocol):
    """Byte stream to the server (``asyncio`` streams in production, memory in tests)."""

    async def write(self, data: bytes) -> None: ...

    async def read_exactly(self, n: int) -> bytes: ...

    async def close(self) -> None: ...


Opener = Callable[[str, int], Awaitable[RconTransport]]


class StreamTransport:
    """:class:`RconTransport` over ``asyncio.open_connection``."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer

    @classmethod
    async def open(cls, host: str, port: int) -> "StreamTransport":
        reader, writer = await asyncio.open_connection(host, port)
        return cls(reader, writer)

    async def write(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def read_exactly(self, n: int) -> bytes:
        return await self._reader.readexactly(n)

    async def close(self) -> None:
        self._writer.close()
        try:
            await self._writer.wait_closed()
        except (ConnectionError, OSError):  # already gone
            pass


class RconClient(PrivilegedAdapter):
    """Async RCON client: ``await connect()``, then ``await command("time query daytime")``."""

    REQUIRED_CHANNELS: ClassVar[tuple[Channel, ...]] = (Channel.RCON, Channel.COMMANDS)

    def __init__(
        self,
        *tokens: CapabilityToken,
        host: str,
        port: int,
        password: str,
        timeout_s: float = 5.0,
        opener: Opener | None = None,
    ) -> None:
        super().__init__(*tokens)
        if not is_loopback_host(host):
            raise RemoteRconRefused(host)
        if not password:
            raise RconAuthError("an RCON password is required")
        self.host = host
        self.port = int(port)
        self.timeout_s = float(timeout_s)
        self._password = password
        self._opener: Opener = opener or StreamTransport.open
        self._transport: RconTransport | None = None
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()
        self.commands_sent = 0

    def __repr__(self) -> str:  # never show the password
        return f"RconClient(host={self.host!r}, port={self.port}, connected={self.connected})"

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *tokens: CapabilityToken,
        env: Mapping[str, str] | None = None,
        opener: Opener | None = None,
        timeout_s: float = 5.0,
    ) -> "RconClient":
        """Build from ``bridge.rcon_host/port`` and the password env var (``NotConfigured`` if unset)."""
        password = settings.secret(settings.bridge.rcon_password_env, component="validation.rcon", env=env)
        return cls(*tokens, host=settings.bridge.rcon_host, port=settings.bridge.rcon_port, password=password, opener=opener, timeout_s=timeout_s)

    @property
    def connected(self) -> bool:
        return self._transport is not None

    def availability(self) -> HealthReport:
        if self.connected:
            return HealthReport(component="validation.rcon", availability=Availability.AVAILABLE, detail=f"{self.host}:{self.port}")
        return HealthReport(
            component="validation.rcon",
            availability=Availability.UNAVAILABLE,
            detail=f"not connected to {self.host}:{self.port}",
            enable_hint="start the local 1.16.1 server with enable-rcon=true and export the RCON password",
        )

    # -- io ----------------------------------------------------------------------------------------------------
    async def _send(self, request_id: int, ptype: int, body: str) -> None:
        assert self._transport is not None
        await self._transport.write(encode_packet(request_id, ptype, body))

    async def _recv(self) -> tuple[int, int, str]:
        assert self._transport is not None
        (length,) = struct.unpack("<i", await self._transport.read_exactly(4))
        if length < 10 or length > MAX_PACKET_BYTES:
            raise RconError(f"RCON packet length {length} out of range")
        return decode_packet(await self._transport.read_exactly(length))

    async def connect(self) -> None:
        """Open the connection and log in; raises :class:`RconAuthError` on a refused password."""
        if self._transport is not None:
            return
        try:
            self._transport = await asyncio.wait_for(self._opener(self.host, self.port), self.timeout_s)
        except (OSError, asyncio.TimeoutError) as exc:
            raise RconError(f"cannot reach RCON at {self.host}:{self.port}: {exc!r}") from exc
        rid = next(self._ids)
        try:
            await self._send(rid, TYPE_LOGIN, self._password)
            while True:
                got_id, ptype, _ = await asyncio.wait_for(self._recv(), self.timeout_s)
                if got_id == -1:
                    raise RconAuthError("the server refused the RCON password")
                if ptype == TYPE_AUTH_RESPONSE and got_id == rid:
                    return
        except BaseException:
            await self.close()
            raise

    async def command(self, cmd: str) -> CommandReply:
        """Run one server command and return its full (re-assembled) feedback."""
        text = cmd.strip().removeprefix("/")
        if len(text.encode("utf-8")) > MAX_COMMAND_BYTES:
            raise RconError(f"command longer than {MAX_COMMAND_BYTES} bytes")
        if "\n" in text:
            raise RconError("one command per call")
        async with self._lock:
            if self._transport is None:
                await self.connect()
            rid = next(self._ids)
            sentinel = next(self._ids)
            try:
                await self._send(rid, TYPE_COMMAND, text)
                parts: list[str] = []
                sentinel_sent = False
                while True:
                    got_id, _, body = await asyncio.wait_for(self._recv(), self.timeout_s)
                    if got_id == -1:
                        raise RconAuthError("RCON session lost its login")
                    if got_id == sentinel and sentinel_sent:
                        break
                    if got_id == rid:
                        parts.append(body)
                        if not sentinel_sent:  # only now: never two requests in flight
                            await self._send(sentinel, TYPE_SENTINEL, "")
                            sentinel_sent = True
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
                await self.close()
                raise RconError(f"RCON command failed: {exc!r}") from exc
            self.commands_sent += 1
            return CommandReply(command=text, text="".join(parts))

    async def close(self) -> None:
        t, self._transport = self._transport, None
        if t is not None:
            try:
                await t.close()
            except (ConnectionError, OSError):
                pass
