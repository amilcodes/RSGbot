"""The motor fast path of the PixelBody (``capture_motor``) over the toy client.

Walking cycles read F3 / HUD / death on a GUI-resolution frame in the event loop while every other
source runs on a full frame in a worker thread (requests.md 14:58: the stop-and-go gait). Covered:
the first call falls back to a full capture; later calls merge the latest full read (as
``hazard_source``) under fresh fast readings; the slow read runs off the event loop and never on
the same sources at the same time as a full capture; a fast F3 without a position falls back to a
full read; a full read older than ``motor_slow_max_age_s`` is not merged; the operator pause gate
is honoured; the bodies without a fast path (and the lease facade) capture fully.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import numpy as np
import pytest

from rsg.bodies.pixel.testing import shared_kit
from rsg.core.observation import ObsChannel, Provenance, Reading
from rsg.core.stamp import Stamp
from rsg.perception.fast import FastRead, gui_grid


class SlowHazards:
    """A HAZARDS source that blocks like a real full-frame detector (records its thread)."""

    channel = ObsChannel.HAZARDS
    provenance = Provenance.PIXEL_DETECTOR
    source_id = "test.slow_hazards"

    def __init__(self, delay_s: float = 0.15) -> None:
        self.delay_s = delay_s
        self.threads: list[str] = []
        self.active = 0
        self.overlap = 0
        self._lock = threading.Lock()

    async def read(self, frame: Any, stamp: Stamp) -> Reading[Any]:
        with self._lock:
            self.active += 1
            if self.active > 1:
                self.overlap += 1
        try:
            self.threads.append(threading.current_thread().name)
            time.sleep(self.delay_s)  # CPU-bound perception: blocks whatever thread runs it
            return Reading(value=(), status="ok", confidence=1.0, provenance=self.provenance, stamp=stamp, source=self.source_id)
        finally:
            with self._lock:
                self.active -= 1


def _rig_kw(slow: SlowHazards | None = None) -> dict[str, Any]:
    kit = shared_kit()
    srcs = kit.sources() + ([slow] if slow is not None else [])
    return {"sources": srcs, "motor_fast": kit.fast_path()}



async def test_first_motor_capture_is_a_full_read_then_fast_reads_merge_it(make_rig):
    slow = SlowHazards(0.0)
    r = await make_rig(**_rig_kw(slow))
    body = r.body
    first = await body.capture_motor()  # no full read yet: a full capture
    assert first.hazard_source is None and first.f3.value_or_none() is not None
    assert body.motor_stats["fast"] == 0
    obs = await body.capture_motor()
    assert body.motor_stats["fast"] == 1
    f3 = obs.f3.value_or_none()
    assert f3 is not None and f3.xyz is not None and abs(f3.xyz.x - r.client.position.x) < 1e-6
    assert obs.hazard_source is not None and obs.hazard_source.frame_id in (first.frame_id, obs.frame_id)  # the newest full read
    assert obs.get(ObsChannel.HAZARDS).known and obs.get(ObsChannel.SCREEN).known
    assert obs.f3.source == "perception.overlay.f3" and obs.frame_id != first.frame_id


async def test_fast_reads_equal_the_full_readers_on_the_toy_client(make_rig):
    r = await make_rig(**_rig_kw())
    full = await r.body.capture()
    fast = await r.body.capture_motor()
    a, b = full.f3.value_or_none(), fast.f3.value_or_none()
    assert a is not None and b is not None
    assert (a.xyz, a.facing, a.block) == (b.xyz, b.facing, b.block)


async def test_the_slow_read_runs_in_a_worker_thread_and_motion_is_not_blocked(make_rig):
    slow = SlowHazards(0.25)
    r = await make_rig(**_rig_kw(slow))
    body = r.body
    await body.capture_motor()  # full read (event loop thread)
    t0 = time.perf_counter()
    for _ in range(3):
        await body.capture_motor()  # the first starts a 250 ms worker read; none waits for it
    dt = time.perf_counter() - t0
    assert dt < 0.2, dt
    assert any(name.startswith("rsg-slow-perception") for name in slow.threads), slow.threads
    obs = await body.capture()  # a full capture waits for the worker: the sources are never shared
    assert obs.get(ObsChannel.HAZARDS).known
    assert slow.overlap == 0
    assert body.motor_report()["slow"] >= 1


async def test_a_fast_f3_without_position_falls_back_to_a_full_read(make_rig):
    r = await make_rig(**_rig_kw())
    body = r.body
    await body.capture_motor()

    def blind_read(gui_px: np.ndarray, stamp: Stamp, *, frame_id: int, wall: float | None = None) -> FastRead:
        return FastRead({ObsChannel.F3: Reading.unknown(provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="perception.overlay.f3", detail="XYZ line unreadable")}, 0.1)

    body.motor_fast.read = blind_read
    obs = await body.capture_motor()
    assert body.motor_stats["fallbacks"] == 1
    assert obs.hazard_source is None and obs.f3.value_or_none() is not None  # the full read's F3


async def test_a_full_read_older_than_the_max_age_is_not_merged(make_rig):
    slow = SlowHazards(0.0)
    r = await make_rig(**_rig_kw(slow))
    body = r.body
    await body.capture_motor()
    body.motor_slow_max_age_s = 0.0
    body.motor_slow_period_s = 3600.0  # no new worker read
    await asyncio.sleep(0.02)
    obs = await body.capture_motor()
    assert obs.hazard_source is None
    hz = obs.get(ObsChannel.HAZARDS)
    assert not hz.known and "no full read within" in (hz.detail or "")
    assert obs.f3.value_or_none() is not None
    assert body.motor_stats["stale"] == 1


async def test_without_a_fast_path_capture_motor_is_a_full_capture(make_rig):
    r = await make_rig(sources=shared_kit().sources(), motor_fast=False)
    assert r.body.motor_fast is None
    await r.body.capture_motor()
    obs = await r.body.capture_motor()
    assert obs.hazard_source is None and r.body.motor_stats["fast"] == 0


async def test_capture_motor_waits_for_the_operator_pause(make_rig):
    r = await make_rig(**_rig_kw())
    body = r.body
    await body.capture_motor()
    closed = {"v": True}

    class Gate:
        def exempt_active(self) -> None:
            return None

        async def wait_open(self, cancel: Any = None) -> None:
            while closed["v"]:
                await asyncio.sleep(0.01)

    body.controller.operator_gate = Gate()
    body.controller.operator_closed = lambda: closed["v"]  # type: ignore[method-assign]
    task = asyncio.create_task(body.capture_motor())
    await asyncio.sleep(0.08)
    assert not task.done()  # no frame while the operator pause is on
    closed["v"] = False
    obs = await asyncio.wait_for(task, 2.0)
    assert obs.f3.value_or_none() is not None


def test_gui_grid_keeps_the_partial_last_row_and_column():
    px = np.arange(7 * 8 * 3, dtype=np.uint8).reshape(7, 8, 3)
    g = gui_grid(px, 3)
    assert g.shape == (3, 3, 3)
    assert np.array_equal(g[0, 0], px[1, 1]) and np.array_equal(g[1, 1], px[4, 4])
    assert np.array_equal(g[2, 0], px[6, 1])  # partial last row: its only visible pixel row
    assert np.array_equal(g[0, 2], px[1, 7]) and np.array_equal(g[2, 2], px[6, 7])
    sub = gui_grid(px, 2, origin=(2, 1), size=(4, 4))
    assert sub.shape == (2, 2, 3) and np.array_equal(sub[0, 0], px[2, 3])
    assert gui_grid(px, 1).shape == px.shape
    box = gui_grid(np.full((7, 8, 3), 9, np.uint8), 3, resample="box")
    assert box.shape == (3, 3, 3) and int(box.min()) == int(box.max()) == 9


async def test_offloaded_full_reads_leave_the_event_loop_free(make_rig):
    """With offload_reads the agent's own perception tick (capture) no longer blocks the walk."""
    slow = SlowHazards(0.25)
    r = await make_rig(**_rig_kw(slow))
    body = r.body
    body.offload_reads = True
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    t = asyncio.create_task(ticker())
    try:
        obs = await body.capture()
    finally:
        t.cancel()
    assert obs.get(ObsChannel.HAZARDS).known and obs.f3.value_or_none() is not None
    assert ticks >= 10  # the loop kept running during the 250 ms read
    assert slow.threads and all(n.startswith("rsg-slow-perception") for n in slow.threads)
