"""Operator pause (Ctrl+Alt+Shift+P): the persistent flag, the gate, the InputController and
PixelBody hooks, the Quartz event tag, the coordinator and the daemon's decisions.

Fakes only: no listener, no event tap, no OS input. Every flag / heartbeat file lives in tmp_path.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from rsg.bodies.pixel.operator import OperatorPauseCoordinator, maybe_coordinator
from rsg.core.clock import PauseReason
from rsg.shell import input as input_mod
from rsg.shell.errors import FocusLost
from rsg.shell.operator_daemon import (
    FLAG_ALTERNATE,
    FLAG_CONTROL,
    FLAG_SHIFT,
    KEYCODE_P,
    InputEvent,
    OperatorDaemon,
    SingleInstance,
    applescript_string,
    osascript_notify,
    running_daemon_pid,
)
from rsg.shell.operator_pause import (
    STATE_DIR_ENV,
    SYNTHETIC_EVENT_TAG,
    OperatorGate,
    OperatorPause,
    OperatorPaused,
    SessionHeartbeat,
)


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv(STATE_DIR_ENV, str(tmp_path / "rsg_state"))


def _flag(tmp_path: Path) -> OperatorPause:
    return OperatorPause(tmp_path / "operator_pause.json")


# -- the flag -----------------------------------------------------------------------------------------------


def test_flag_set_clear_toggle_and_file(tmp_path):
    f = _flag(tmp_path)
    assert f.read().paused is False  # no file: running
    st = f.set_paused("hotkey", by="test")
    assert st.paused and st.reason == "hotkey" and st.since is not None
    d = json.loads(f.path.read_text())
    assert d["paused"] is True and d["reason"] == "hotkey" and d["by"] == "test"
    since = st.since
    assert f.set_paused("cli").since == since  # re-labelled, same pause
    assert f.toggle("cli").paused is False
    assert f.toggle("cli").paused is True
    with pytest.raises(ValueError):
        f.set_paused("because")
    assert not list(tmp_path.glob(".operator_pause.json.*"))  # no temp files left behind


def test_flag_reads_external_writes_and_fails_closed(tmp_path):
    f = _flag(tmp_path)
    other = _flag(tmp_path)
    assert not f.is_paused()
    other.set_paused("cli")
    assert f.is_paused()  # stat cache sees the replace
    other.clear()
    assert not f.is_paused()
    f.path.write_text("{not json")
    st = f.read()
    assert st.paused and st.reason == "corrupt"
    f.clear()
    assert not f.is_paused()


def test_module_helpers_use_the_state_dir(tmp_path):
    from rsg.shell import operator_pause as op

    assert op.pause_path() == tmp_path / "rsg_state" / "operator_pause.json"
    op.set_paused("cli")
    assert op.is_paused() and op.read_state().reason == "cli"
    op.clear()
    assert not op.is_paused()


def test_wait_until_resumed_is_cancellable(tmp_path):
    f = _flag(tmp_path)
    f.set_paused("cli")
    calls = []
    assert f.wait_until_resumed(0.0, cancel=lambda: len(calls) > 2, sleep=lambda s: calls.append(s)) is False
    f.clear()
    assert f.wait_until_resumed(0.0) is True


async def test_await_resumed(tmp_path):
    f = _flag(tmp_path)
    f.set_paused("hotkey")
    task = asyncio.create_task(f.await_resumed(0.01))
    await asyncio.sleep(0.05)
    assert not task.done()
    f.clear()
    assert await asyncio.wait_for(task, 1.0) is True


def test_heartbeat_activity_and_injection_window(tmp_path):
    t = [1000.0]
    hb = SessionHeartbeat(tmp_path / "hb.json", now=lambda: t[0])
    assert not hb.active()
    assert hb.beat("test")
    assert hb.active() and not hb.beat("test")  # throttled
    t[0] += 10.0
    assert not hb.active()
    hb.beat(tags_events=False, injecting=True)
    d = hb.read()
    assert d["tags_events"] is False and d["inject_until"] > t[0]


# -- the gate -----------------------------------------------------------------------------------------------


async def test_gate_flag_latch_and_task_local_exemption(tmp_path):
    f = _flag(tmp_path)
    g = OperatorGate(f, poll_s=0.01)
    assert not g.closed()
    f.set_paused("cli")
    assert g.closed()
    with g.exempt("test"):
        assert not g.closed()

        async def other() -> bool:
            return g.closed()

        # a task created inside the exempt block inherits it; one created elsewhere does not
        assert await asyncio.create_task(other()) is False
    assert g.closed()
    f.clear()
    g.latch("resume sequence")
    assert g.closed()
    waiter = asyncio.create_task(g.wait_open())
    await asyncio.sleep(0.05)
    assert not waiter.done()
    g.unlatch()
    assert await asyncio.wait_for(waiter, 1.0) >= 0.0
    assert g.blocks == 1


def test_gate_fails_closed_on_a_broken_flag():
    class Broken:
        def read(self) -> Any:
            raise OSError("disk gone")

    assert OperatorGate(Broken()).closed()


# -- InputController hooks ------------------------------------------------------------------------------------


async def _press(controller: Any, key: str, hold_s: float = 0.0) -> None:
    async with controller.batch(f"press.{key}") as b:
        b.press(key)
        if hold_s:
            await b.sleep(hold_s)


async def test_batch_releases_and_waits_while_paused(make_rig, tmp_path):
    f = _flag(tmp_path)
    rig = await make_rig(operator_gate=OperatorGate(f, poll_s=0.01))
    c, be = rig.body.controller, rig.client.backend
    await _press(c, "w")
    assert "w" in be.down
    f.set_paused("hotkey")
    n = len(be.events)
    task = asyncio.create_task(_press(c, "a"))
    await asyncio.sleep(0.1)
    assert not task.done()
    assert "w" not in be.down and not c.held  # released before waiting
    assert not [e for e in be.events[n:] if e[0] in ("key_down", "mouse_down", "move_relative", "move_to")]  # nothing sent while paused
    f.clear()
    await asyncio.wait_for(task, 1.0)
    assert "a" in be.down


async def test_a_pause_mid_batch_aborts_it_and_releases(make_rig, tmp_path):
    f = _flag(tmp_path)
    rig = await make_rig(operator_gate=OperatorGate(f, poll_s=0.01))
    c, be = rig.body.controller, rig.client.backend
    task = asyncio.create_task(_press(c, "w", hold_s=2.0))
    await asyncio.sleep(0.1)
    assert "w" in be.down
    f.set_paused("user_input")
    with pytest.raises(OperatorPaused):
        await asyncio.wait_for(task, 1.0)
    assert "w" not in be.down and not c.held


async def test_keys_held_between_batches_are_released_by_the_watchdog(make_rig, tmp_path):
    f = _flag(tmp_path)
    rig = await make_rig(operator_gate=OperatorGate(f, poll_s=0.01))
    c, be = rig.body.controller, rig.client.backend
    await _press(c, "w")  # set_keys-style hold that outlives its batch
    f.set_paused("cli")
    await asyncio.sleep(0.6)  # the body's input watchdog runs every 0.25 s
    assert "w" not in be.down and not c.held


async def test_resume_never_assumes_focus(make_rig, tmp_path):
    f = _flag(tmp_path)
    rig = await make_rig(operator_gate=OperatorGate(f, poll_s=0.01))
    f.set_paused("hotkey")
    task = asyncio.create_task(_press(rig.body.controller, "w"))
    await asyncio.sleep(0.05)
    rig.focus.blur()  # the operator used another app meanwhile
    f.clear()
    with pytest.raises(FocusLost) as ei:
        await asyncio.wait_for(task, 1.0)
    assert not isinstance(ei.value, OperatorPaused)
    assert "w" not in rig.client.backend.down


async def test_the_kill_switch_ends_a_paused_wait(make_rig, tmp_path):
    from rsg.shell.errors import InputKilled

    f = _flag(tmp_path)
    rig = await make_rig(operator_gate=OperatorGate(f, poll_s=0.01))
    f.set_paused("hotkey")
    task = asyncio.create_task(_press(rig.body.controller, "w"))
    await asyncio.sleep(0.05)
    rig.hotkeys.fire()  # Ctrl+Alt+Shift+K while paused
    with pytest.raises(InputKilled):
        await asyncio.wait_for(task, 1.0)
    assert "w" not in rig.client.backend.down


async def test_exempt_context_passes_and_heartbeat_marks_injection(make_rig, tmp_path):
    f = _flag(tmp_path)
    hb = SessionHeartbeat(tmp_path / "hb.json")
    gate = OperatorGate(f, hb, poll_s=0.01)
    rig = await make_rig(operator_gate=gate)
    f.set_paused("cli")
    with gate.exempt("test"):
        await asyncio.wait_for(_press(rig.body.controller, "w"), 1.0)
    assert "w" in rig.client.backend.down
    rec = hb.read()
    assert rec is not None and rec["tags_events"] is False and rec["inject_until"] > rec["t"]  # RecordingBackend does not tag


async def test_no_gate_means_no_change(make_rig):
    rig = await make_rig()
    assert rig.body.controller.operator_gate is None  # injected test OS: no ~/.rsg flag
    await _press(rig.body.controller, "w")
    assert "w" in rig.client.backend.down


def test_injected_os_gets_no_default_gate_but_real_os_does(monkeypatch):
    import rsg.bodies.pixel as pixel

    src = Path(pixel.__file__).read_text()
    assert "operator_gate = OperatorGate.default()" in src and "if operator_gate is None and not injected_os" in src


# -- Quartz event tag ---------------------------------------------------------------------------------------


class _FakeQuartz:
    kCGEventSourceStateHIDSystemState = 1
    kCGHIDEventTap = 0
    kCGEventSourceUserData = 42
    kCGMouseEventDeltaX = 4
    kCGMouseEventDeltaY = 5
    kCGEventMouseMoved = 5
    kCGEventLeftMouseDragged = 6
    kCGEventRightMouseDragged = 7
    kCGEventLeftMouseDown, kCGEventLeftMouseUp = 1, 2
    kCGEventRightMouseDown, kCGEventRightMouseUp = 3, 4
    kCGEventOtherMouseDown, kCGEventOtherMouseUp = 25, 26
    kCGMouseButtonLeft, kCGMouseButtonRight, kCGMouseButtonCenter = 0, 1, 2
    kCGEventFlagMaskShift = 1 << 17

    def __init__(self) -> None:
        self.posted: list[dict[str, Any]] = []

    def CGEventSourceCreate(self, state: int) -> str:
        return "source"

    def CGEventCreateKeyboardEvent(self, src: Any, code: int, down: bool) -> dict[str, Any]:
        return {"kind": "key", "code": code, "down": down}

    def CGEventCreateMouseEvent(self, src: Any, kind: int, loc: Any, btn: int) -> dict[str, Any]:
        return {"kind": kind}

    def CGEventCreate(self, src: Any) -> dict[str, Any]:
        return {}

    def CGEventGetLocation(self, ev: Any) -> tuple[float, float]:
        return (0.0, 0.0)

    def CGEventSetFlags(self, ev: dict[str, Any], flags: int) -> None:
        ev["flags"] = flags

    def CGEventSetIntegerValueField(self, ev: dict[str, Any], field: int, value: int) -> None:
        ev[field] = value

    def CGEventPost(self, tap: int, ev: dict[str, Any]) -> None:
        self.posted.append(ev)

    def CGEventPostToPid(self, pid: int, ev: dict[str, Any]) -> None:
        self.posted.append(ev)


def test_quartz_backend_tags_every_event(monkeypatch):
    fq = _FakeQuartz()
    monkeypatch.setattr(input_mod, "quartz", lambda component=None: fq)
    b = input_mod.QuartzBackend(target_pid=77)
    b.key_down("w")
    b.key_up("w")
    b.mouse_down("mouse.left")
    b.move_relative(3, -2)
    b.mouse_up("mouse.left")
    b.release_to_target(["w"])
    assert len(fq.posted) == 6
    assert all(ev[fq.kCGEventSourceUserData] == SYNTHETIC_EVENT_TAG for ev in fq.posted)
    assert input_mod.QuartzBackend.tags_events is True and input_mod.PynputBackend.tags_events is False


# -- PixelBody captures --------------------------------------------------------------------------------------


async def test_captures_wait_while_paused_except_exempt(make_rig, tmp_path):
    f = _flag(tmp_path)
    gate = OperatorGate(f, poll_s=0.01)
    rig = await make_rig(operator_gate=gate)
    grabs = []
    orig = rig.grabber.grab
    rig.grabber.grab = lambda region: (grabs.append(1), orig(region))[1]  # type: ignore[method-assign]
    f.set_paused("user_input")
    task = asyncio.create_task(rig.body.capture())
    await asyncio.sleep(0.1)
    assert not task.done() and not grabs  # the operator's screen is never grabbed
    with gate.exempt("coordinator"):
        await rig.body.observe()
    assert grabs
    f.clear()
    await asyncio.wait_for(task, 2.0)


# -- the coordinator ----------------------------------------------------------------------------------------


class _Activator:
    """Records whether the flag said "paused" at each activation (it never may)."""

    def __init__(self, rig: Any, flag: OperatorPause, *, focus: bool = True) -> None:
        self.rig = rig
        self.flag = flag
        self.calls: list[bool] = []
        self.focus = focus

    def __call__(self) -> dict[str, Any]:
        self.calls.append(self.flag.is_paused())
        if self.focus:
            self.rig.focus.focus(self.rig.window)
        return {"ok": self.focus}


async def _rig_with_coordinator(make_rig, tmp_path, **kw: Any) -> tuple[Any, OperatorPause, Any, OperatorPauseCoordinator, _Activator]:
    f = _flag(tmp_path)
    gate = OperatorGate(f, poll_s=0.01)
    rig = await make_rig(operator_gate=gate)
    pc = rig.pause_controller()
    act = _Activator(rig, f, focus=kw.pop("activate_focus", True))
    logs: list[tuple[str, str]] = []
    coord = maybe_coordinator(rig.body, agent_pause=pc, activate=kw.pop("activate", act), log_fn=lambda a, r="": logs.append((a, r)), poll_s=0.01, retry_s=0.02, **kw)
    assert coord is not None
    coord.logs = logs  # type: ignore[attr-defined]
    await rig.body.observe()  # a fresh screen reading, as the 20 Hz pump keeps one
    return rig, f, pc, coord, act


def _escapes(rig: Any) -> int:
    return sum(1 for line in rig.client.log if line.startswith("escape"))


async def test_coordinator_pauses_in_front_and_resumes_after_reactivation(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path)
    c = rig.body.controller
    await _press(c, "w")
    f.set_paused("hotkey")
    await coord.step()
    assert coord.paused and c.operator_closed()
    assert "w" not in rig.client.backend.down
    assert rig.client.screen == "pause_menu" and pc.paused and _escapes(rig) == 1
    assert pc.accountant._open is not None and pc.accountant._open.reason is PauseReason.OPERATOR
    assert coord.current is not None and coord.current.mode.startswith("in-game pause")
    # a skill's batch waiting at the gate does not move before the coordinator's resume sequence
    pending = asyncio.create_task(_press(c, "a"))
    f.clear()
    await asyncio.sleep(0.05)
    assert not pending.done()  # latched: the flag alone does not open the gate
    rig.body.actuator.relock_pending = False
    await coord.step()
    assert not coord.paused and not c.operator_closed()
    assert act.calls == [False]  # activated once, after the flag cleared
    assert rig.client.screen == "in_game" and not pc.paused
    assert rig.body.actuator.relock_pending is True
    await asyncio.wait_for(pending, 1.0)
    assert "a" in rig.client.backend.down
    rec = coord.record()
    assert rec["count"] == 1 and rec["intervals"][0]["reason"] == "hotkey" and "re-captured" in rec["intervals"][0]["resume"]
    assert any(a.startswith("operator pause (hotkey)") for a, _ in coord.logs) and any(a == "operator resume" for a, _ in coord.logs)  # type: ignore[attr-defined]


async def test_coordinator_presses_nothing_when_the_game_is_not_in_front(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path)
    rig.focus.blur()
    f.set_paused("user_input")
    await coord.step()
    assert coord.current is not None and coord.current.mode.startswith("none: the game is not frontmost")
    assert _escapes(rig) == 0 and rig.client.screen == "in_game" and not pc.paused
    assert act.calls == []  # never activated while paused
    f.clear()
    await coord.step()
    assert len(act.calls) == 1 and not coord.paused
    assert rig.client.screen == "in_game" and _escapes(rig) == 0


async def test_coordinator_keeps_pausing_when_paused_again_during_the_resume(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path, activate_focus=False)
    rig.focus.blur()
    f.set_paused("hotkey")
    await coord.step()
    f.clear()

    async def pause_again() -> None:
        await asyncio.sleep(0.1)
        f.set_paused("user_input")

    asyncio.create_task(pause_again())
    await asyncio.wait_for(coord.step(), 2.0)
    assert coord.paused and rig.body.controller.operator_closed()
    assert act.calls and not any(act.calls)  # tried while running only, never while the flag said paused


async def test_a_game_that_cannot_come_back_does_not_hang_the_resume(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path, activate_focus=False, resume_timeout_s=0.1)
    rig.focus.blur()
    f.set_paused("cli")
    await coord.step()
    f.clear()
    await asyncio.wait_for(coord.step(), 2.0)
    assert not coord.paused and not rig.body.controller.operator_closed()
    with pytest.raises(FocusLost):  # the next input reports the problem itself
        await _press(rig.body.controller, "w")
    assert any("could not be brought back" in a for a, _ in coord.logs)  # type: ignore[attr-defined]


async def test_coordinator_uses_the_tick_freeze_when_available(make_rig, tmp_path):
    class Freezer:
        def __init__(self) -> None:
            self.ops: list[str] = []

        def available(self) -> tuple[bool, str]:
            return True, "test"

        async def freeze(self) -> None:
            self.ops.append("freeze")

        async def unfreeze(self) -> None:
            self.ops.append("unfreeze")

    fz = Freezer()
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path, freezer=fz)
    f.set_paused("cli")
    await coord.step()
    assert fz.ops == ["freeze"] and _escapes(rig) == 0 and coord.current is not None and coord.current.mode == "tick_freeze"
    f.clear()
    await coord.step()
    assert fz.ops == ["freeze", "unfreeze"] and rig.client.screen == "in_game"


async def test_unavailable_freezer_is_recorded_and_the_in_game_pause_used(make_rig, tmp_path):
    class NoFreeze:
        def available(self) -> tuple[bool, str]:
            return False, "oracle tick freeze not allowed: SYNC_STEPPING is not granted"

        async def freeze(self) -> None:
            raise AssertionError("never called")

        async def unfreeze(self) -> None:
            raise AssertionError("never called")

    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path, freezer=NoFreeze())
    f.set_paused("cli")
    await coord.step()
    assert rig.client.screen == "pause_menu" and "SYNC_STEPPING" in (coord.freeze_unavailable or "")
    assert coord.record()["tick_freeze"].startswith("oracle tick freeze not allowed")


async def test_a_think_pause_in_progress_is_left_to_its_owner(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path)
    await pc.pause(PauseReason.THINK_ARBITER)
    esc = _escapes(rig)
    f.set_paused("hotkey")
    await coord.step()
    assert coord.current is not None and coord.current.mode.startswith("already paused")
    # the owner's resume (Executive._ensure_running) waits at the gate while paused
    resume = asyncio.create_task(pc.resume())
    await asyncio.sleep(0.1)
    assert not resume.done() and rig.client.screen == "pause_menu"
    f.clear()
    await coord.step()
    assert _escapes(rig) == esc  # the coordinator pressed nothing
    await asyncio.wait_for(resume, 2.0)
    assert rig.client.screen == "in_game" and not pc.paused


async def test_runner_mode_waits_for_the_operator_to_bring_the_game_back(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path, activate=None)
    f.set_paused("hotkey")
    await coord.step()
    assert rig.client.screen == "pause_menu"
    rig.focus.blur()
    f.clear()

    async def operator_clicks_the_game() -> None:
        await asyncio.sleep(0.15)
        rig.focus.focus(rig.window)

    asyncio.create_task(operator_clicks_the_game())
    leave = asyncio.create_task(coord.step())
    await asyncio.sleep(0.05)
    assert not leave.done() and rig.client.screen == "pause_menu"  # never resumed before the focus check passes
    await asyncio.wait_for(leave, 2.0)
    assert rig.client.screen == "in_game" and not pc.paused and not coord.paused
    assert any("frontmost" in a for a, _ in coord.logs)  # type: ignore[attr-defined]


async def test_wait_resumed_blocks_while_paused(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path)
    f.set_paused("cli")
    task = asyncio.create_task(coord.wait_resumed())
    await asyncio.sleep(0.3)
    assert not task.done()
    f.clear()
    assert await asyncio.wait_for(task, 1.0) > 0.0


async def test_coordinator_task_runs_and_stops(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path)
    coord.start()
    f.set_paused("hotkey")
    for _ in range(100):
        await asyncio.sleep(0.01)
        if coord.paused and rig.client.screen == "pause_menu":
            break
    assert coord.paused and rig.client.screen == "pause_menu"
    f.clear()
    for _ in range(200):
        await asyncio.sleep(0.01)
        if not coord.paused:
            break
    assert not coord.paused and rig.client.screen == "in_game"
    await coord.stop()


def test_maybe_coordinator_needs_a_gate():
    class Body:
        controller = type("C", (), {"operator_gate": None})()

    assert maybe_coordinator(Body()) is None


# -- the daemon (pure decisions) -----------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.t = 10_000.0

    def __call__(self) -> float:
        return self.t


def _daemon(tmp_path: Path, **kw: Any) -> tuple[OperatorDaemon, OperatorPause, SessionHeartbeat, _Clock, list[str]]:
    clk = _Clock()
    f = OperatorPause(tmp_path / "p.json", now=clk)
    hb = SessionHeartbeat(tmp_path / "hb.json", now=clk)
    notes: list[str] = []
    d = OperatorDaemon(f, hb, notify=lambda title, msg: notes.append(msg), now=clk, heartbeat_cache_s=0.0, **kw)
    d.prime()
    return d, f, hb, clk, notes


def _ev(clk: _Clock, kind: str = "key", *, tagged: bool = False, **kw: Any) -> InputEvent:
    return InputEvent(kind, tagged, clk.t, **kw)


def test_hotkey_toggles_and_notifies(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path)
    assert d.on_hotkey().paused and f.read().reason == "hotkey"
    assert notes and "PAUSED" in notes[-1]
    clk.t += 5
    assert not d.on_hotkey().paused
    assert "RESUMED" in notes[-1] and len(notes) == 2


def test_real_input_pauses_only_during_an_agent_session(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path)
    assert d.on_input(_ev(clk)) is None and not f.is_paused()  # no session: the operator's own business
    hb.beat("attempt")
    assert d.on_input(_ev(clk, tagged=True)) is None  # the agent's own (tagged) event
    st = d.on_input(_ev(clk, "button"))
    assert st is not None and st.paused and st.reason == "user_input" and st.detail == "button"
    assert "PAUSED" in notes[-1] and "input" in notes[-1]
    clk.t += 10  # stale heartbeat: the session ended
    f.clear()
    d.poll()
    assert d.on_input(_ev(clk)) is None and not f.is_paused()


def test_small_mouse_jitter_is_ignored_but_a_real_move_pauses(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path, move_threshold=6.0)
    hb.beat("attempt")
    assert d.on_input(_ev(clk, "move", dx=1, dy=1)) is None
    assert d.on_input(_ev(clk, "move", dx=2, dy=0)) is None
    assert d.on_input(_ev(clk, "move", dx=2, dy=1)).paused  # type: ignore[union-attr]


def test_resume_grace_and_the_hotkey_chord(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path, resume_grace_s=2.0)
    hb.beat("attempt")
    chord = FLAG_CONTROL | FLAG_ALTERNATE | FLAG_SHIFT
    assert d.on_input(_ev(clk, "key", keycode=KEYCODE_P, flags=chord)) is None  # the hotkey itself
    # the hotkey's modifiers auto-pause first; the hotkey then KEEPS the pause (relabelled)
    assert d.on_input(_ev(clk, "flags", flags=FLAG_CONTROL)).paused  # type: ignore[union-attr]
    assert d.on_hotkey().paused and f.read().reason == "hotkey"
    clk.t += 30
    assert not d.on_hotkey().paused  # resume
    hb.beat("attempt", force=True)
    clk.t += 1.0
    assert d.on_input(_ev(clk, "flags", flags=0)) is None  # releasing the modifiers: inside the grace
    clk.t += 1.5
    assert d.on_input(_ev(clk, "key", keycode=0, flags=0)).paused  # type: ignore[union-attr]


def test_a_resume_made_elsewhere_also_gets_the_grace(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path, resume_grace_s=2.0)
    hb.beat("attempt")
    OperatorPause(f.path).set_paused("cli")
    d.poll()
    clk.t += 1.0
    hb.beat("attempt", force=True)
    OperatorPause(f.path).clear()  # rsg operator resume
    assert d.on_input(_ev(clk, "key", keycode=0)) is None and not f.is_paused()
    clk.t += 2.5
    hb.beat("attempt", force=True)
    assert d.on_input(_ev(clk, "key", keycode=0)).paused  # type: ignore[union-attr]


def test_untagged_input_inside_a_pynput_injection_window_is_ignored(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path)
    hb.beat("ops session", tags_events=False, injecting=True)
    assert d.on_input(_ev(clk)) is None and not f.is_paused()
    clk.t += 2.0
    hb.beat(force=True)
    assert d.on_input(_ev(clk)).paused  # type: ignore[union-attr]


def test_poll_notifies_changes_made_elsewhere(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path)
    assert d.poll() is None and notes == []
    OperatorPause(f.path).set_paused("cli")
    assert d.poll().paused and "rsg operator pause" in notes[-1]  # type: ignore[union-attr]
    OperatorPause(f.path).clear()
    assert d.poll() is not None and "RESUMED" in notes[-1]
    assert d.poll() is None and len(notes) == 2


def test_no_auto_pause_mode(tmp_path):
    d, f, hb, clk, notes = _daemon(tmp_path, auto_pause=False)
    hb.beat("attempt")
    assert d.on_input(_ev(clk)) is None and not f.is_paused()


def test_single_instance_lock(tmp_path):
    p = tmp_path / "d.pid"
    a, b = SingleInstance(p), SingleInstance(p)
    assert running_daemon_pid(p) is None
    assert a.acquire()
    assert not b.acquire()
    import os

    assert running_daemon_pid(p) == os.getpid()
    a.release()
    assert running_daemon_pid(p) is None
    assert b.acquire()
    b.release()


def test_notification_is_a_display_notification_only():
    calls: list[list[str]] = []
    osascript_notify('t"1', 'say "hi"\\', popen=lambda argv, **kw: calls.append(argv))
    assert calls == [["osascript", "-e", 'display notification "say \\"hi\\"\\\\" with title "t\\"1"']]
    assert applescript_string("a") == '"a"'


# -- review fixes: a pause during the resume sequence, a kill while paused ---------------------------------


async def test_a_resume_exemption_does_not_pass_a_fresh_pause(tmp_path):
    f = _flag(tmp_path)
    g = OperatorGate(f, poll_s=0.01)
    g.latch("resume sequence")
    with g.exempt("operator resume", while_flagged=False):
        assert not g.closed()  # the latch alone is bypassed
        f.set_paused("user_input")
        assert g.closed() and g.exempt_active() == "operator resume"  # a fresh pause is not
    with g.exempt("operator pause: in-game pause"):
        assert not g.closed()  # the in-game pause press passes while flagged


async def test_paused_again_during_the_resume_sequence_sends_nothing_more(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path)
    f.set_paused("hotkey")
    await coord.step()
    assert pc.paused and _escapes(rig) == 1
    f.clear()

    def activate_then_pause_again() -> dict[str, Any]:
        rig.focus.focus(rig.window)
        f.set_paused("user_input")  # the operator grabs the Mac again right after the game came back
        return {"ok": True}

    coord.activate = activate_then_pause_again
    n = len(rig.client.backend.events)
    await asyncio.wait_for(coord.step(), 2.0)
    sent = [e for e in rig.client.backend.events[n:] if e[0] in ("key_down", "mouse_down", "move_relative", "move_to")]
    assert sent == []  # the resume sequence aborted before pressing anything
    assert coord.paused and rig.body.controller.operator_closed() and pc.paused
    assert coord.intervals == [] and any("paused again while resuming" in note for note in coord.current.notes)
    f.clear()
    coord.activate = act
    await asyncio.wait_for(coord.step(), 2.0)
    assert not coord.paused and not pc.paused and rig.client.screen == "in_game"


async def test_a_kill_while_paused_ends_a_waiting_capture_without_grabbing(make_rig, tmp_path):
    f = _flag(tmp_path)
    rig = await make_rig(operator_gate=OperatorGate(f, poll_s=0.01))
    grabs = []
    orig = rig.grabber.grab
    rig.grabber.grab = lambda region: (grabs.append(1), orig(region))[1]  # type: ignore[method-assign]
    f.set_paused("hotkey")
    task = asyncio.create_task(rig.body.capture())
    await asyncio.sleep(0.05)
    assert not task.done()
    rig.hotkeys.fire()  # Ctrl+Alt+Shift+K while paused
    obs = await asyncio.wait_for(task, 1.0)
    assert obs is not None and not grabs


async def test_the_coordinator_never_activates_after_a_kill(make_rig, tmp_path):
    rig, f, pc, coord, act = await _rig_with_coordinator(make_rig, tmp_path)
    rig.focus.blur()
    f.set_paused("cli")
    await coord.step()
    rig.hotkeys.fire()
    f.clear()
    await asyncio.wait_for(coord.step(), 2.0)
    assert act.calls == [] and not coord.paused
