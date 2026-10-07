"""Operator kill switch: preempts every lease, releases every key, refuses all further input."""

import asyncio
import threading

import pytest

from rsg.core.body import KeyState, LookMode
from rsg.core.bodylock import BodyLock, Priority
from rsg.core.errors import BodyLockLost
from rsg.core.events import BodyLockChanged, OperatorKill
from rsg.shell.killswitch import OPERATOR_OWNER, parse_hotkey


def test_parse_hotkey():
    assert parse_hotkey("<ctrl>+<alt>+<shift>+k") == (frozenset({"<ctrl>", "<alt>", "<shift>"}), "k")
    for bad in ("k", "<ctrl>", "<hyper>+k", "<ctrl>+kk", "<ctrl>+<shift>"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


async def test_kill_switch_preempts_a_running_skill(make_rig):
    r = await make_rig()
    lock = BodyLock(r.body, publish=r.bus.publish)
    r.body.bind_lock(lock)
    lease = await lock.acquire("skill:overworld.mine", Priority.SKILL)
    assert (await lease.body.set_keys(KeyState(forward=True, attack=True))).ok
    assert r.client.backend.down == {"w", "mouse.left"}

    lease_op = await r.body.kill_switch.trigger("operator pressed the hotkey")

    assert r.client.backend.down == set()  # every key released at once
    assert not lease.active and lease.revoked_by == OPERATOR_OWNER
    with pytest.raises(BodyLockLost):
        await lease.body.look(5.0, 0.0, LookMode.REL)
    assert lease_op is not None and lease_op.priority is Priority.OPERATOR and lock.current() is lease_op
    assert [e.reason for e in r.sink.of(OperatorKill)] == ["operator pressed the hotkey"]
    assert any(e.preempted == "skill:overworld.mine" for e in r.sink.of(BodyLockChanged))
    # even the operator's own lease cannot inject any more: input is dead for this process
    res = await lease_op.body.set_keys(KeyState(forward=True))
    assert not res.ok and res.reason == "pixel.killed"
    assert r.client.backend.down == set()
    assert not r.body.kill_switch.armed


async def test_hotkey_from_the_listener_thread(make_rig):
    r = await make_rig()
    lock = BodyLock(r.body, publish=r.bus.publish)
    r.body.bind_lock(lock)
    killed: list[str] = []
    r.body.kill_switch.on_kill(killed.append)
    await r.body.set_keys(KeyState(sprint=True, forward=True))
    assert r.hotkeys.hotkey == r.settings.input.kill_switch_hotkey  # started with the body
    t = threading.Thread(target=r.hotkeys.fire)
    t.start()
    t.join()
    assert r.client.backend.down == set()  # released synchronously on the listener thread
    for _ in range(100):
        if killed:
            break
        await asyncio.sleep(0.01)
    assert killed == ["operator hotkey"] and r.sink.of(OperatorKill)
    assert lock.current() is not None and lock.current().priority is Priority.OPERATOR
    r.hotkeys.fire()  # a second press changes nothing
    await asyncio.sleep(0.02)
    assert len(r.sink.of(OperatorKill)) == 1


async def test_kill_without_a_bound_lock_still_stops_input(make_rig):
    r = await make_rig()
    await r.body.set_keys(KeyState(forward=True))
    lease = await r.body.kill_switch.trigger()
    assert lease is None and r.client.backend.down == set() and r.body.controller.killed
    assert r.sink.of(OperatorKill)


async def test_stopping_the_body_stops_the_listener(make_rig):
    r = await make_rig()
    await r.body.stop()
    assert r.hotkeys.stopped


def test_pynput_listener_start_waits_until_ready(monkeypatch):
    """The listener must be ready (its keyboard-layout lookup done) before start() returns: on macOS a
    Quartz key event created concurrently with that lookup aborts the process (TIS/TSM thread check)."""
    import sys
    import types

    from rsg.shell.killswitch import PynputHotkeyListener

    calls: list[str] = []

    class FakeGlobalHotKeys:
        def __init__(self, mapping):
            calls.append("init:" + ",".join(mapping))
            self.daemon = False

        def start(self):
            calls.append("start")

        def wait(self):
            calls.append("wait")

        def stop(self):
            calls.append("stop")

    keyboard = types.SimpleNamespace(GlobalHotKeys=FakeGlobalHotKeys)
    monkeypatch.setitem(sys.modules, "pynput", types.SimpleNamespace(keyboard=keyboard))
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard)
    lst = PynputHotkeyListener()
    lst.start("<ctrl>+<alt>+<shift>+k", lambda: None)
    assert calls == ["init:<ctrl>+<alt>+<shift>+k", "start", "wait"]
    lst.stop()
    assert calls[-1] == "stop"
