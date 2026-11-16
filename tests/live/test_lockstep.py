"""Lockstep game time (rsg/live/lockstep.py): exact tick steps after the input barrier, batch waits and body waits
as steps, one tick for a read made with keys held when nothing else passed time."""
from __future__ import annotations

import asyncio

from types import SimpleNamespace
from typing import Any

from rsg.core.body import KeyState
from rsg.live.lockstep import LockstepTicker
from rsg.motor.context import MotorContext


class FakeStepper:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    async def step(self, n: int) -> dict[str, Any]:
        self.log.append(("step", n))
        return {"stepped": n}


class FakeTransport:
    def __init__(self, log: list[Any], queued: list[int]) -> None:
        self.log, self.queued = log, queued

    async def call(self, op: str, args: Any) -> dict[str, Any]:
        self.log.append(op)
        return {"queued": self.queued.pop(0) if self.queued else 0}


class FakeBackend:
    def __init__(self, log: list[Any], queued: list[int]) -> None:
        self.log = log
        self.transport = FakeTransport(log, queued)

    async def flush(self, timeout_s: float = 1.0) -> float:
        self.log.append("flush")
        return 0.0


async def _nosleep(s: float) -> None:
    return None


async def test_ticks_pass_only_after_every_posted_event_is_applied():
    log: list[Any] = []
    t = LockstepTicker(FakeStepper(log), FakeBackend(log, [2, 1, 0]), sleep=_nosleep)
    assert await t.pass_ticks(20) == 20
    # flushed, polled until the mod's queue was empty, then one exact 20-tick step
    assert log == ["flush", "input.status", "input.status", "input.status", ("step", 20)]
    assert t.ticks == 20 and t.steps == 1


async def test_long_waits_are_chunked_at_the_mods_max_step_and_zero_is_free():
    log: list[Any] = []
    t = LockstepTicker(FakeStepper(log), None, max_step=64, sleep=_nosleep)
    assert await t.pass_ticks(150) == 150
    assert [x for x in log if isinstance(x, tuple)] == [("step", 64), ("step", 64), ("step", 22)]
    assert await t.pass_ticks(0) == 0 and t.ticks == 150


def test_a_wall_wait_becomes_at_least_one_tick():
    assert LockstepTicker.ticks_for(0.0) == 1  # a tap must see a tick
    assert LockstepTicker.ticks_for(0.06) == 1
    assert LockstepTicker.ticks_for(1.0) == 20


async def test_a_batch_wait_in_lockstep_is_an_exact_step_with_the_keys_down():
    from tests.body_pixel.test_input import rig

    r = rig()
    log: list[Any] = []

    class Ticker:
        ticks = 0

        @staticmethod
        def ticks_for(seconds: float) -> int:
            return LockstepTicker.ticks_for(seconds)

        async def pass_ticks(self, n: int) -> int:
            log.append(("step", n, sorted(r.ctl.held)))
            return n

    r.ctl.ticker = Ticker()
    t0 = r.wall()
    async with r.ctl.batch("walk") as b:
        b.press("w")
        await b.sleep(1.0)
        b.release("w")
    assert log == [("step", 20, ["w"])]
    assert r.wall() == t0  # no wall-clock sleep: the world runs only in the step


def _mc(ticker: Any) -> MotorContext:
    mc = MotorContext.__new__(MotorContext)
    mc.ctx = SimpleNamespace(extras={"lockstep": ticker})
    mc.keys = KeyState()
    mc._lockstep_seen = None
    mc.lockstep_read_ticks = 0
    return mc


async def test_a_read_with_keys_held_passes_a_tick_only_when_nothing_else_did():
    log: list[Any] = []
    t = LockstepTicker(FakeStepper(log), None, sleep=_nosleep)
    mc = _mc(t)
    await mc._lockstep_read_tick()  # first read: nothing to compare with
    mc.keys = KeyState(attack=True)
    await mc._lockstep_read_tick()  # holding attack, no tick since the last read: one tick
    await mc._lockstep_read_tick()  # and again (a loop that reads until the block breaks)
    assert log == [("step", 1), ("step", 1)]
    await t.pass_ticks(5)  # an explicit wait between reads
    await mc._lockstep_read_tick()  # time already passed: no extra tick
    assert log == [("step", 1), ("step", 1), ("step", 5)]
    mc.keys = KeyState()
    await mc._lockstep_read_tick()  # no key held: a frozen read is free
    assert len(log) == 3 and mc.lockstep_read_ticks == 2


async def test_without_lockstep_reads_never_step():
    mc = _mc(None)
    mc.keys = KeyState(attack=True)
    await mc._lockstep_read_tick()
    await mc._lockstep_read_tick()
    assert mc.lockstep_read_ticks == 0


async def test_a_read_after_a_camera_turn_passes_one_tick_so_the_crosshair_ray_follows():
    """Live 2026-10-19 RSG-2: F3's targeted block uses the rotation of the last tick, so look-ahead reads made right
    after frozen turns saw the block at the old angle and stopped 42% of forward moves as DROP AHEAD."""
    log: list[Any] = []
    t = LockstepTicker(FakeStepper(log), None, sleep=_nosleep)
    mc = _mc(t)
    await mc._lockstep_read_tick()
    t.turned = True  # InputBatch.move_relative
    await mc._lockstep_read_tick()  # after the turn: one tick, then the ray matches the camera
    await mc._lockstep_read_tick()  # no new turn: free
    assert log == [("step", 1)] and t.turned is False and mc.lockstep_read_ticks == 1


def test_a_relative_turn_in_a_batch_marks_the_ticker():
    from tests.body_pixel.test_input import rig

    r = rig()
    r.ctl.ticker = SimpleNamespace(turned=False)
    with _nullbatch(r) as b:
        b.move_relative(30, -10)
    assert r.ctl.ticker.turned is True


class _nullbatch:
    def __init__(self, r: Any) -> None:
        from rsg.shell.input import InputBatch

        self.b = InputBatch.__new__(InputBatch)
        self.b.c = r.ctl
        self.b.name = "look"
        self.b._timed = lambda f: f()

    def __enter__(self) -> Any:
        return self.b

    def __exit__(self, *a: Any) -> None:
        return None


async def test_a_running_window_lets_the_world_tick_on_its_own_and_freezes_it_again():
    """Live 2026-10-21 RSG-9: pie_scan failed in the Nether, "could not step into 'tick'": the F3 profiler chart shows
    each frame's own profile, and a lockstep frame has no client tick in it. pie_scan runs inside ticker.running()."""
    log: list[Any] = []
    slept: list[float] = []

    class Freezer:
        async def unfreeze(self, owner: str) -> None:
            log.append(("unfreeze", owner))

        async def freeze(self, owner: str) -> None:
            log.append(("freeze", owner))

    async def sleep(s: float) -> None:
        slept.append(s)

    t = LockstepTicker(FakeStepper(log), None, sleep=sleep)
    async with t.running() as free:
        assert free is False and await t.pass_ticks(20) == 20  # no freezer: nothing to release, it steps as before
    assert log == [("step", 20)]
    log.clear()
    t.freezer = Freezer()
    async with t.running() as free:
        assert free and await t.pass_ticks(20) == 20
    assert log == [("unfreeze", "lockstep"), ("freeze", "lockstep")] and slept and abs(slept[-1] - 1.0) < 1e-9
    assert not t.free and await t.pass_ticks(5) == 5 and log[-1] == ("step", 5)
    # a wall-clock limit freezes the world even while the block's reads hang (live 2026-10-22: frames stalled in a
    # pie_scan and the world ran 80 s with lava 0.8 blocks away)
    log.clear()
    async with t.running(max_s=0.02) as free:
        assert free
        await asyncio.sleep(0.1)
        assert log == [("unfreeze", "lockstep"), ("freeze", "lockstep")] and not t.free
    assert log == [("unfreeze", "lockstep"), ("freeze", "lockstep")] and t.watchdog_freezes == 1


async def test_trace_to_a_file_streams_each_step(tmp_path, monkeypatch):
    path = tmp_path / "trace.jsonl"
    monkeypatch.setenv("RSG_LOCKSTEP_TRACE", str(path))
    log: list[Any] = []
    t = LockstepTicker(FakeStepper(log), None, sleep=_nosleep)
    await t.pass_ticks(3)
    await t.pass_ticks(1)
    import json

    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["n"] for r in rows] == [3, 1]
    assert all({"t", "step_ms", "barrier_ms", "who"} <= set(r) for r in rows)
    assert len(t.record()["trace"]) == 2


async def test_trace_off_writes_nothing(monkeypatch):
    monkeypatch.delenv("RSG_LOCKSTEP_TRACE", raising=False)
    t = LockstepTicker(FakeStepper([]), None, sleep=_nosleep)
    await t.pass_ticks(2)
    assert t.trace is None and t.trace_path is None and "trace" not in t.record()
