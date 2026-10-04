"""Tick source for the state body: the server's world age carried by every snapshot.

``current_tick()`` returns ``WireSnapshot.server_tick``, the world age of the last server time
packet: an exact sample of the server's count, never an interpolation. With the Mineflayer world the
server sends one time packet per ``server.time_packet_interval_ticks`` (20 ticks), so the value is
exact but up to one second old (IGT precision about +-1 s, never ahead of the server); with the
fake worlds every snapshot carries the exact age. While the world is frozen (pause-tier rehearsal)
the age stops, so IGT stops.

The runner creates the ``GameClock`` before the body, so the tick source is created first and
bound to the bridge client once the body exists::

    ticks = BridgeTickSource()
    clock = GameClock(tick_source=ticks)
    body = build_state_body(settings, ruleset, clock, bus, *tokens, tick_source=ticks)
    await body.start()   # returns once the bridge has reported a world tick
    clock.start()        # anchors on that exact count

Until bound (or before the first snapshot) ``current_tick()`` is None and ``GameClock`` falls back
to its wall-time estimate.
"""

from .client import StateBridgeClient


class BridgeTickSource:
    """``rsg.core.clock.TickSource`` over the latest bridge snapshot (server time-packet samples)."""

    def __init__(self) -> None:
        self._client: StateBridgeClient | None = None

    def bind(self, client: StateBridgeClient) -> None:
        self._client = client

    @property
    def bound(self) -> bool:
        return self._client is not None

    def current_tick(self) -> int | None:
        if self._client is None or self._client.latest is None:
            return None
        return self._client.latest.server_tick
