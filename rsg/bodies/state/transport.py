"""Message transports for the bridge protocol: a WebSocket client and an in-memory pair.

:class:`WebSocketTransport` talks to ``bridge/mineflayer/bridge.mjs``. :class:`MemoryTransport`
connects to an in-process server object (the :class:`~rsg.bodies.state.fake_bridge.FakeBridge`
test double) so the client is exercised without Node or a socket.
"""

import asyncio
from typing import Protocol, runtime_checkable

from rsg.core.errors import NotConfigured, Unavailable


class TransportClosed(Unavailable):
    """The bridge connection is gone."""


@runtime_checkable
class Transport(Protocol):
    async def connect(self) -> None: ...

    async def send(self, text: str) -> None: ...

    async def recv(self) -> str:
        """Next inbound message; raises :class:`TransportClosed` when the connection ends."""
        ...

    async def close(self) -> None: ...


class WebSocketTransport:
    """``websockets`` client transport to the Node bridge."""

    def __init__(self, url: str, *, connect_timeout_s: float = 10.0, max_size: int = 64 * 1024 * 1024) -> None:
        self.url = url
        self.connect_timeout_s = connect_timeout_s
        self.max_size = max_size
        self._ws: object | None = None

    async def connect(self) -> None:
        from websockets.asyncio.client import connect

        try:
            self._ws = await asyncio.wait_for(connect(self.url, max_size=self.max_size), self.connect_timeout_s)
        except (OSError, asyncio.TimeoutError) as exc:
            raise NotConfigured(
                "bridge.mineflayer",
                f"no Mineflayer bridge answers at {self.url} ({exc!r}); start it with "
                "`node bridge/mineflayer/bridge.mjs` (npm install first) or let BridgeProcess spawn it",
                config_key="bridge.bridge_port",
                doc="docs/ENABLING.md#mineflayer-bridge",
            ) from exc

    async def send(self, text: str) -> None:
        if self._ws is None:
            raise TransportClosed("bridge transport is not connected")
        from websockets.exceptions import ConnectionClosed

        try:
            await self._ws.send(text)  # type: ignore[attr-defined]
        except ConnectionClosed as exc:
            raise TransportClosed(f"bridge connection closed: {exc}") from exc

    async def recv(self) -> str:
        if self._ws is None:
            raise TransportClosed("bridge transport is not connected")
        from websockets.exceptions import ConnectionClosed

        try:
            msg = await self._ws.recv()  # type: ignore[attr-defined]
        except ConnectionClosed as exc:
            raise TransportClosed(f"bridge connection closed: {exc}") from exc
        return msg if isinstance(msg, str) else msg.decode("utf-8")

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()  # type: ignore[attr-defined]
            self._ws = None


class MemoryServer(Protocol):
    """In-process server side: receives request text, pushes outbound text through ``emit``."""

    def attach(self, emit: "asyncio.Queue[str | None]") -> None: ...

    async def handle(self, text: str) -> None: ...

    def detach(self) -> None: ...


class MemoryTransport:
    """Transport to an in-process :class:`MemoryServer` (tests and offline tools)."""

    def __init__(self, server: MemoryServer) -> None:
        self.server = server
        self._inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self._open = False

    async def connect(self) -> None:
        self._inbox = asyncio.Queue()  # a reconnect never sees the previous connection's close marker
        self.server.attach(self._inbox)
        self._open = True

    async def send(self, text: str) -> None:
        if not self._open:
            raise TransportClosed("memory transport is closed")
        await self.server.handle(text)

    async def recv(self) -> str:
        msg = await self._inbox.get()
        if msg is None:
            self._open = False
            raise TransportClosed("memory transport closed by the server")
        return msg

    async def close(self) -> None:
        if self._open:
            self._open = False
            self.server.detach()
            self._inbox.put_nowait(None)
