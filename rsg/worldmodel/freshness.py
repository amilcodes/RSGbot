"""Per-channel freshness: carry the last good reading for a short window, then mark it STALE.

A channel that momentarily reports UNKNOWN (occlusion, an animation frame, a GUI covering
the overlay) keeps its last known value for ``fresh_ticks`` with its ORIGINAL stamp, so
consumers can always compute the age. Between ``fresh_ticks`` and ``expire_ticks`` the
carried value is STALE with reduced confidence. After that the current UNKNOWN /
UNAVAILABLE reading is passed through: a value that was not observed recently is not a
value.

A known reading that arrives already older than ``fresh_ticks`` (a source returning a
cached value) is also marked STALE.
"""

from typing import Any

from rsg.core.observation import ObsChannel, Reading, ReadingStatus
from rsg.core.stamp import Stamp
from rsg.core.version import TICKS_PER_SECOND

from .config import WorldModelConfig

_GOOD = (ReadingStatus.OK, ReadingStatus.LOW_CONFIDENCE)


def age_ticks(now: Stamp, then: Stamp) -> float:
    """Ticks between two stamps: IGT ticks when both have them, else wall seconds x 20."""
    if now.tick is not None and then.tick is not None:
        return float(now.tick - then.tick)
    return (now.wall - then.wall) * TICKS_PER_SECOND


def is_fresh_value(reading: Reading[Any]) -> bool:
    """A reading observed now: known and not already STALE."""
    return reading.known and reading.status in _GOOD


def stale_copy(reading: Reading[Any], factor: float, detail: str) -> Reading[Any]:
    """Copy of a known reading with status STALE and confidence scaled by ``factor``."""
    return Reading(
        value=reading.value,
        status=ReadingStatus.STALE,
        confidence=max(0.0, min(1.0, reading.confidence * factor)),
        provenance=reading.provenance,
        stamp=reading.stamp,
        source=reading.source,
        detail=detail,
    )


class FreshnessTracker:
    """Holds the last good reading per key and applies the channel's freshness policy."""

    def __init__(self, config: WorldModelConfig) -> None:
        self._config = config
        self._last_good: dict[str, tuple[ObsChannel, Reading[Any]]] = {}

    def fuse(self, key: str, channel: ObsChannel, current: Reading[Any], now: Stamp) -> Reading[Any]:
        """Return the reading to publish for ``key`` given this tick's ``current`` reading."""
        policy = self._config.freshness_for(channel)
        if current.known:
            if current.status is ReadingStatus.STALE:
                return current  # the source already says so; never re-held as good
            age = age_ticks(now, current.stamp)
            if age <= policy.fresh_ticks:
                self._last_good[key] = (channel, current)
                return current
            return stale_copy(current, policy.stale_confidence_factor, f"reading is {age:.0f} ticks old")
        held = self._last_good.get(key)
        if held is None or policy.expire_ticks == 0:
            return current
        last = held[1]
        age = age_ticks(now, last.stamp)
        if age <= policy.fresh_ticks:
            return last
        if age <= policy.expire_ticks:
            return stale_copy(last, policy.stale_confidence_factor, f"carried over; {age:.0f} ticks since last read ({current.status.value} now)")
        del self._last_good[key]
        return current

    def forget(self, key: str) -> None:
        """Drop the held value (e.g. after a death, a HUD carried across it would be wrong)."""
        self._last_good.pop(key, None)

    def forget_all(self) -> None:
        self._last_good.clear()
