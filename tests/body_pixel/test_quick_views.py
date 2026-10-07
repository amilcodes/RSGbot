"""The instant survey port (rsg.bodies.pixel.sweep.ModQuickViews) against a client that models the
practice mod's frame latency in real time.

Live S1 2026-10-07 (attempt 162022): a 4-view look-around took ~4 s and an 8-view one ~8 s, the
camera visibly stepping round; ``commander.survey`` timed out its 8 s budget twice. The user: "it
should be able to do that without me even seeing, in a split second".

The fake client renders at 60 fps and the mod captures at most 30 frames a second, as live: a look
event queued at time T is applied at the head of the first frame rendered after T, a frame's capture
time (header ``wall_ms``) is the end of its rendering, and ``frame.get`` with ``after_seq`` blocks
until the next capture. The REAL :class:`ModFrameGrabber` (``grab_after``) runs over it. Each view
must show its commanded yaw (never the frame before the turn) and an 8-view sweep must take well
under half a second of wall time.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import numpy as np
import pytest

from rsg.bodies.pixel.sweep import ModQuickViews
from rsg.core.observation import Frame
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.core.units import wrap_degrees
from rsg.shell.mod_frames import ModFrame, ModFrameGrabber

FPS = 60.0
CAPTURE_HZ = 30.0
RENDER_S = 0.012  # time from a frame's head to its readback
ACK_S = 0.0015  # loopback round trip of input.events


class FakeModClient:
    """The game loop as the mod sees it (timing only; pixels encode the facing of each frame)."""

    def __init__(self) -> None:
        self.t0 = time.time()
        self.yaw = 0.0
        self.pitch = 0.0
        self.pending: list[tuple[float, float, float]] = []  # (queued at, dyaw, dpitch)
        self.lock = threading.Lock()
        self.generation = 1
        self.hello = {"fb": [64, 36]}
        self.gets = 0
        self.last_seq = 0

    # input side
    def queue(self, dyaw: float, dpitch: float) -> None:
        with self.lock:
            self.pending.append((time.time() + ACK_S / 2.0, dyaw, dpitch))

    def _facing_at_head(self, head: float) -> tuple[float, float]:
        with self.lock:
            for ev in [e for e in self.pending if e[0] <= head]:
                self.pending.remove(ev)
                self.yaw = wrap_degrees(self.yaw + ev[1])
                self.pitch += ev[2]
            return self.yaw, self.pitch

    # frame side (ModFrameClient.get)
    def get(self, region: Any = None, *, scale: int = 1, fmt: str = "bgr", resample: str = "box", max_age_ms: int = 200, after_seq: int | None = None, min_frame: int | None = None, timeout_ms: int = 2000) -> ModFrame:
        self.gets += 1
        now = time.time()
        k = int((now - self.t0) * FPS) + 1  # the next frame to start rendering
        step = int(FPS // CAPTURE_HZ)
        k += (-k) % step  # captured frames only (every other one at 30 Hz)
        head = self.t0 + k / FPS
        cap = head + RENDER_S
        if cap > now:
            time.sleep(cap - now)
        yaw, pitch = self._facing_at_head(head)
        self.last_seq += 1
        px = np.zeros((36, 64, 3), np.uint8)
        px[0, 0, 0] = int(round((yaw % 360.0) / 2.0))  # the facing this frame shows (2-degree steps)
        header = {"seq": self.last_seq, "frame": k, "wall_ms": cap * 1000.0, "fb": [64, 36]}
        return ModFrame(header, px)


class FakeBackend:
    def __init__(self, client: FakeModClient) -> None:
        self.client = client
        self.engage_info = {"deg_per_count": 0.15, "fps": FPS, "invert_y": False}
        self.status = {"fps": FPS}

    async def flush(self) -> float:
        await asyncio.sleep(ACK_S)
        return time.time()


class FakeActuator:
    def __init__(self, client: FakeModClient) -> None:
        self.client = client
        self.counts: list[tuple[int, int]] = []

    async def turn_counts(self, dx: int, dy: int, *, name: str = "turn") -> None:
        self.counts.append((dx, dy))
        self.client.queue(dx * 0.15, dy * 0.15)


class GrabberCapture:
    """ScreenCapture.grab_after over the real ModFrameGrabber (no window: the full frame)."""

    def __init__(self, grabber: ModFrameGrabber) -> None:
        self.grabber = grabber
        self.ids = 0

    async def grab_after(self, min_wall_ms: float) -> Frame:
        px = await asyncio.to_thread(self.grabber.grab_after, (0.0, 0.0, 0.0, 0.0), min_wall_ms)
        self.ids += 1
        return Frame(frame_id=self.ids, pixels=px, wall=time.monotonic())


@pytest.fixture
def rs() -> Ruleset:
    r = Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, run_id="test-quick-views")
    install_ruleset(r)
    return r


def _port(rs: Ruleset) -> tuple[ModQuickViews, FakeModClient, FakeActuator, ModFrameGrabber]:
    client = FakeModClient()
    grabber = ModFrameGrabber(rs.require(Channel.FRAME_MOD), client=client)  # type: ignore[arg-type]
    act = FakeActuator(client)

    async def read(frame: Frame, channels: Any) -> Any:
        raise AssertionError("no perception during the sweep")

    return ModQuickViews(actuator=act, backend=FakeBackend(client), capture=GrabberCapture(grabber), read=read), client, act, grabber


@pytest.mark.parametrize("views", [4, 8])
async def test_a_sweep_takes_a_split_second_and_every_frame_shows_its_turn(rs, views):
    port, client, act, grabber = _port(rs)
    await port.capture.grab_after(0.0)  # a frame before the sweep (the start facing)
    step = 360.0 / views
    t0 = time.perf_counter()
    frames = [await port.view(step if k else 0.0, 0.0) for k in range(views)]
    wall = time.perf_counter() - t0
    shown = [int(f.pixels[0, 0, 0]) * 2.0 for f in frames]
    want = [wrap_degrees(k * step) % 360.0 for k in range(views)]
    assert shown == pytest.approx(want, abs=2.0), "a frame from before its turn was taken"
    budget = 0.5 if views == 8 else 0.3
    assert wall < budget, f"{views} views took {wall * 1000:.0f} ms"
    per_view = [t + g for t, g in zip(port.turn_ms, port.grab_ms)]
    assert max(per_view) < 1000.0 / CAPTURE_HZ * 2 + 25.0  # one or two captures per view, never a settle wait
    assert act.counts[1] == (round(step / 0.15), 0)  # the mod's own arithmetic: exact counts


async def test_without_a_turn_the_first_new_frame_is_taken(rs):
    port, client, act, grabber = _port(rs)
    t0 = time.perf_counter()
    await port.view(0.0, 0.0)
    assert act.counts == []
    assert time.perf_counter() - t0 < 0.1


def test_the_port_exists_only_for_mod_input_and_mod_frames():
    from types import SimpleNamespace

    mod_backend = SimpleNamespace(flush=lambda: None)
    mod_grabber = SimpleNamespace(capture_path="mod", grab_after=lambda *a: None)
    win_grabber = SimpleNamespace(capture_path="window")
    body = SimpleNamespace(controller=SimpleNamespace(backend=mod_backend), capture_source=SimpleNamespace(grabber=mod_grabber), actuator=object(), read_frame=None)
    assert isinstance(ModQuickViews.for_body(body), ModQuickViews)
    body.capture_source = SimpleNamespace(grabber=win_grabber)
    assert ModQuickViews.for_body(body) is None
    body.capture_source = SimpleNamespace(grabber=mod_grabber)
    body.controller = SimpleNamespace(backend=SimpleNamespace())  # OS input (Quartz): no acknowledgement to wait for
    assert ModQuickViews.for_body(body) is None
