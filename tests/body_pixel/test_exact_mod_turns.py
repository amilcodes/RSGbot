"""With practice-mod input a camera turn uses the mod's exact degrees per count, not the calibrated
gain (live 2026-10-08: a gain copied from a render sibling landed turns slightly off, so every
look_to crawled through move-pause-check corrections for 1-2 s)."""

import asyncio
from types import SimpleNamespace

from rsg.bodies.pixel.actuator import PixelActuator
from rsg.bodies.pixel.aim import AimGain, CountAccumulator


def _actuator(engage_info):
    a = PixelActuator.__new__(PixelActuator)
    a.controller = SimpleNamespace(backend=SimpleNamespace(engage_info=engage_info))
    a.gain = AimGain(counts_per_degree_yaw=7.0, counts_per_degree_pitch=7.0, source="calibrated")
    a._acc = CountAccumulator()
    sent = []

    async def turn_counts(dx, dy, *, name="turn"):
        sent.append((dx, dy))

    a.turn_counts = turn_counts
    return a, sent


def test_mod_turns_use_the_exact_degrees_per_count():
    a, sent = _actuator({"deg_per_count": 0.15, "invert_y": False})
    asyncio.run(a.turn_degrees(30.0, -15.0))
    assert sent == [(200, -100)]


def test_inverted_mouse_flips_the_pitch_counts():
    a, sent = _actuator({"deg_per_count": 0.15, "invert_y": True})
    asyncio.run(a.turn_degrees(30.0, -15.0))
    assert sent == [(200, 100)]


def test_os_input_keeps_the_calibrated_gain():
    a, sent = _actuator({})
    asyncio.run(a.turn_degrees(10.0, 5.0))
    assert sent == [(70, 35)]
