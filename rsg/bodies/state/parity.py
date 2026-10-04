"""Payload parity between the state body and the pixel body.

The stage-two ladder swaps state channels for pixel channels one at a time, so a state payload
must never carry information a pixel reader could not have produced. This module declares, per
channel, which payload fields stay ``None``:

``PIXEL_UNOBSERVABLE``
    fields no frame shows (the pixel body leaves them None or only *estimates* them); the state
    body must leave them None too, even though Mineflayer knows the true value.
``SERVER_ONLY``
    F3 numbers only an integrated single-player server prints (the "SC:" spawn-count line). On the
    dedicated rehearsal server the overlay omits it, so both bodies report None there; with the
    Carpet mob-cap provider the state body emulates the single-player line (``single_player=True``).
``STATE_CANNOT_PRODUCE``
    fields a pixel reader has but a protocol client cannot (frame rate, profiler timings, slice
    colours, the local-difficulty line, which needs the chunk's server-side inhabited time, and the
    day printed on that line; the eligible spawn-chunk count, which Carpet's mob caps do not state).
    The state body reports less here, never more; these are documented asymmetries. Fields that
    one overlay line prints together (``local_difficulty`` + ``day``) are set together or not at all.

:func:`none_fields` lists the None-valued dotted paths of a payload; :func:`parity_violations`
returns the fields a state payload sets that it must not. The table is meant to move to core so
the pixel body's tests share it (see the change request in docs/modules/body_state.md).
"""

from typing import Any

from pydantic import BaseModel

from rsg.core.observation import CHANNEL_PAYLOAD, ObsChannel, ScreenType
from rsg.core.stamp import Stamp

PIXEL_UNOBSERVABLE: dict[ObsChannel, frozenset[str]] = {
    ObsChannel.F3: frozenset(),
    ObsChannel.PIE_CHART: frozenset(),
    ObsChannel.HUD: frozenset({"saturation_estimate"}),
    ObsChannel.SCREEN: frozenset(),
    ObsChannel.DETECTIONS: frozenset(),
    ObsChannel.HAZARDS: frozenset(),
    ObsChannel.SUBTITLES: frozenset(),
    ObsChannel.CHAT: frozenset(),
    ObsChannel.BOSSBAR: frozenset(),
    ObsChannel.EYE_TRACK: frozenset(),
    ObsChannel.DEATH: frozenset(),
}

HUD_INVENTORY_ONLY: frozenset[str] = frozenset({"effects[].remaining_s", "effects[].amplifier"})
"""Effect timers and levels are drawn only on the inventory screen (the HUD shows icons)."""

SERVER_ONLY: dict[ObsChannel, frozenset[str]] = {
    ObsChannel.F3: frozenset({"mob_counts", "spawn_chunks"}),
}

STATE_CANNOT_PRODUCE: dict[ObsChannel, frozenset[str]] = {
    ObsChannel.F3: frozenset({"fps", "local_difficulty", "day", "spawn_chunks"}),
    ObsChannel.PIE_CHART: frozenset({"entries[].pct_of_parent", "entries[].pct_of_total", "entries[].color_rgb"}),
}


def none_fields(payload: Any, prefix: str = "") -> set[str]:
    """Dotted paths of None-valued fields; sequences of models contribute ``name[].field`` paths.

    ``Stamp`` values are bookkeeping (when and from which frame), not observations, and are skipped.
    """
    out: set[str] = set()
    if isinstance(payload, Stamp):
        return out
    if isinstance(payload, BaseModel):
        for name in type(payload).model_fields:
            value = getattr(payload, name)
            path = f"{prefix}{name}"
            if value is None:
                out.add(path)
            elif isinstance(value, BaseModel):
                out |= none_fields(value, path + ".")
            elif isinstance(value, (tuple, list)):
                for item in value:
                    if isinstance(item, BaseModel):
                        out |= none_fields(item, path + "[].")
    elif isinstance(payload, (tuple, list)):
        for item in payload:
            if isinstance(item, BaseModel):
                out |= none_fields(item, prefix + "[].")
    return out


ITEM_DETAIL_SUFFIXES: tuple[str, ...] = ("stack", "stack.damage", "stack.variant")
"""Slot-content paths whose None-ness depends on what is in the slot (empty, no durability, no
potion variant), never on which body read it."""


def significant_none_fields(payload: Any) -> set[str]:
    """:func:`none_fields` without slot-content details (see :data:`ITEM_DETAIL_SUFFIXES`)."""
    return {
        p for p in none_fields(payload) if not any(p == sfx or p.endswith("." + sfx) for sfx in ITEM_DETAIL_SUFFIXES)
    }


def _set_fields(payload: Any) -> set[str]:
    """Dotted paths that carry a value somewhere in the payload."""
    out: set[str] = set()
    if isinstance(payload, Stamp):
        return out
    if isinstance(payload, BaseModel):
        for name in type(payload).model_fields:
            value = getattr(payload, name)
            if value is None:
                continue
            out.add(name)
            if isinstance(value, BaseModel):
                out |= {f"{name}.{p}" for p in _set_fields(value)}
            elif isinstance(value, (tuple, list)):
                for item in value:
                    if isinstance(item, BaseModel):
                        out |= {f"{name}[].{p}" for p in _set_fields(item)}
    elif isinstance(payload, (tuple, list)):
        for item in payload:
            out |= {f"[].{p}" for p in _set_fields(item)}
    return out


def must_be_none(channel: ObsChannel, screen: ScreenType | None = None, *, single_player: bool = False) -> frozenset[str]:
    """Fields a state payload of ``channel`` must leave None in this context."""
    fields = set(PIXEL_UNOBSERVABLE.get(channel, frozenset()))
    if channel is ObsChannel.HUD and screen is not ScreenType.INVENTORY:
        fields |= HUD_INVENTORY_ONLY
    if not single_player:
        fields |= SERVER_ONLY.get(channel, frozenset())
    return frozenset(fields)


def parity_violations(
    channel: ObsChannel, payload: Any, screen: ScreenType | None = None, *, single_player: bool = False
) -> list[str]:
    """Fields set in ``payload`` that a pixel reader could not have observed (empty = parity holds)."""
    problems = sorted(_set_fields(payload) & must_be_none(channel, screen, single_player=single_player))
    return [f"{channel.value}: {p} is set but no frame shows it" for p in problems]


def payload_type_ok(channel: ObsChannel, value: Any) -> bool:
    """True when ``value`` has the CHANNEL_PAYLOAD type of ``channel``."""
    expected = CHANNEL_PAYLOAD[channel]
    origin = getattr(expected, "__origin__", None)
    if origin is tuple:
        (item_type, _ellipsis) = expected.__args__
        return isinstance(value, tuple) and all(isinstance(v, item_type) for v in value)
    return isinstance(value, expected)
