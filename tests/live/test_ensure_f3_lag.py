"""The F3 overlay toggles: ``_ensure_f3`` must not press it a second time before a frame drawn after
the first press could show it (live 2026-10-08: two presses 0.3 s apart, the first reported as
``pixel.focus_lost`` but delivered, opened and closed the overlay on both instances)."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from rsg.core.body import PrimitiveResult
from rsg.core.observation import ObsChannel
from rsg.live.director import SegmentDirector


class _Read:
    def __init__(self, value, detail=""):
        self._v, self.detail = value, detail

    def value_or_none(self):
        return self._v


class _LaggedF3Body:
    """F3 visible in frames only ``lag_s`` after the press that opened it; every press toggles."""

    def __init__(self, lag_s: float, press_ok: bool):
        self.lag_s, self.press_ok = lag_s, press_ok
        self.toggles: list[float] = []
        self.actuator = SimpleNamespace(press_chord=self._press)

    async def _press(self, chord):
        self.toggles.append(time.monotonic())
        return PrimitiveResult(ok=self.press_ok, reason=None if self.press_ok else "pixel.focus_lost")

    async def observe(self):
        now = time.monotonic()
        shown = sum(1 for t in self.toggles if now - t >= self.lag_s) % 2 == 1
        f3 = SimpleNamespace(xyz=(0.0, 64.0, 0.0), dimension="overworld") if shown else None
        return {ObsChannel.F3: _Read(f3, "" if shown else "F3 overlay not visible")}


def _director():
    d = SegmentDirector.__new__(SegmentDirector)
    d._oplog = lambda *a, **k: None
    return d


@pytest.mark.parametrize("press_ok", [True, False])
def test_one_press_when_frames_lag(press_ok):
    body = _LaggedF3Body(lag_s=0.45, press_ok=press_ok)
    asyncio.run(_director()._ensure_f3(SimpleNamespace(body=body)))
    assert len(body.toggles) == 1
