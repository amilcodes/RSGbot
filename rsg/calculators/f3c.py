"""F3+C clipboard text: parsing and the tap-safety numbers (pure; no I/O).

Flag: OFF by default. F3+C is legal in 1.16.1 RSG (it marks the run "F3"; whitelisted
calculators read it), but the ruleset input policy denies the chord unless the declared
``calculator_mode`` is ``f3c_clipboard`` (docs/ARCHITECTURE.md section 3). The I/O side
(clipboard save / restore, the tap guard) is :mod:`rsg.skills.endgame.f3c_reader`.

The 1.16.1 client copies::

    /execute in <dimension id> run tp @s <x> <y> <z> <yaw> <pitch>

with ``%.2f`` (Locale.ROOT) for every number; the yaw is NOT wrapped. Holding F3 and C
together for 10 s throws a deliberate debug crash (the client counts from the moment both are
down and resets on the next key event with either up), so the chord is only ever TAPPED:
:data:`F3C_MAX_HOLD_S` is the hard ceiling the reader enforces, 40x below the crash.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DEBUG_CRASH_HOLD_S = 10.0
F3C_MAX_HOLD_S = 0.25
"""Longest the reader lets the F3+C chord last (press to release) before it disables itself."""

_NUM = r"(-?\d+\.\d{2})"
_F3C_RE = re.compile(rf"^/execute in ([a-z0-9_.-]+:[a-z0-9_./-]+) run tp @s {_NUM} {_NUM} {_NUM} {_NUM} {_NUM}$")


@dataclass(frozen=True)
class F3CReading:
    dimension: str
    x: float
    y: float
    z: float
    yaw_text: str  # kept as text: the yaw ledger compares exact hundredths
    pitch_text: str

    @property
    def yaw(self) -> float:
        return float(self.yaw_text)

    @property
    def pitch(self) -> float:
        return float(self.pitch_text)


def parse_f3c(text: str | None) -> F3CReading | None:
    """The F3+C line, or None when ``text`` is anything else (the clipboard did not change, or
    holds the user's own content)."""
    if not text:
        return None
    m = _F3C_RE.match(text.strip())
    if m is None:
        return None
    dim, x, y, z, yaw, pitch = m.groups()
    return F3CReading(dim, float(x), float(y), float(z), yaw, pitch)


__all__ = ["DEBUG_CRASH_HOLD_S", "F3CReading", "F3C_MAX_HOLD_S", "parse_f3c"]
