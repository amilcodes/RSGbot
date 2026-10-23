"""Background input through the practice mod (rsg.shell.mod_input) against the fake oracle.

Covers: the GLFW key / button mapping, key / look / click / GUI-cursor events reaching the mod in
order, release on errors (suspension, denial, heartbeat lapse, a lost session) and on
cancellation, auto re-engage after a heartbeat lapse, refusal outside TRAINING / VALIDATION,
the PixelBody wiring (input_path="mod") and the window-image crop. Nothing here touches a real
game, window server or OS input.
"""

from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest

from rsg.core.clock import GameClock
from rsg.core.config import ClientSettingsProfile, InputConfig, Settings
from rsg.core.errors import CapabilityError, ContractViolation, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.events import EventBus
from rsg.core.input_policy import InputPolicy
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client
from rsg.shell.capture import MssGrabber
from rsg.shell.errors import FocusLost, GeometryChanged
from rsg.shell.fakes import StaticWindowLister, game_window
from rsg.shell.input import InputController
from rsg.shell.keys import KEYBOARD_KEYS, MOUSE_BUTTONS, KeyMap, PhysicalDenylist
from rsg.shell.mod_input import GLFW_KEYCODES, MOUSE_GLFW, ModInputBackend, ModInputGuard
from rsg.shell.window import GameWindow, WindowFinder
from rsg.shell.window_capture import crop_window_image


# -- fixtures ----------------------------------------------------------------------------------------------------


@pytest.fixture
def rs() -> Ruleset:
    r = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, run_id="test-mod-input")
    install_ruleset(r)
    return r


@pytest.fixture
async def server():
    async with FakePracticeServer(gates={"remote_input": None}) as srv:
        yield srv


def located_window() -> GameWindow:
    win = GameWindow(WindowFinder(StaticWindowLister([game_window()]), InputConfig().window_title_regex), ClientSettingsProfile())
    win.locate()
    return win


class Setup:
    def __init__(self, rs: Ruleset, server: FakePracticeServer, *, enforce: bool = True, **backend_kw) -> None:
        self.server = server
        self.client = make_client(server, *client_tokens(rs, Channel.INPUT_MOD))
        self.window = located_window()
        self.suspended: list[str] = []
        backend_kw.setdefault("heartbeat_s", 0.05)
        self.backend = ModInputBackend(rs.require(Channel.INPUT_MOD), transport=self.client, window=self.window,
                                       on_operator_suspend=self.suspended.append, close_transport=True, **backend_kw)
        self.guard = ModInputGuard(self.backend, self.window)
        policy = InputPolicy.for_ruleset(rs) if enforce else InputPolicy(enforce=False)
        self.ctl = InputController(self.backend, denylist=PhysicalDenylist.build(policy, KeyMap.default()), focus=self.guard)

    @property
    def mod(self):
        return self.server.remote_input

    async def settle(self, s: float = 0.15) -> None:
        await asyncio.sleep(s)


async def started(rs: Ruleset, server: FakePracticeServer, **kw) -> Setup:
    st = Setup(rs, server, **kw)
    await st.backend.start_input()
    return st


def evs(applied, *, include_reconciled: bool = True):
    out = []
    for e in applied:
        if e.get("reconciled") and not include_reconciled:
            continue
        t = e["t"]
        if t == "key":
            out.append(("key", e["code"], e["action"]))
        elif t == "button":
            out.append(("button", e["button"], e["action"]))
        elif t == "look":
            out.append(("look", e["dx"], e["dy"]))
        elif t == "cursor":
            out.append(("cursor", e["x"], e["y"]))
        else:
            out.append((t,))
    return out


# -- mapping ------------------------------------------------------------------------------------------------------


def test_glfw_map_covers_every_physical_key():
    assert set(KEYBOARD_KEYS) <= set(GLFW_KEYCODES), sorted(set(KEYBOARD_KEYS) - set(GLFW_KEYCODES))
    assert set(MOUSE_BUTTONS) == set(MOUSE_GLFW)
    assert (GLFW_KEYCODES["w"], GLFW_KEYCODES["a"], GLFW_KEYCODES["z"]) == (87, 65, 90)
    assert (GLFW_KEYCODES["1"], GLFW_KEYCODES["0"], GLFW_KEYCODES["space"]) == (49, 48, 32)
    assert (GLFW_KEYCODES["escape"], GLFW_KEYCODES["enter"], GLFW_KEYCODES["f3"], GLFW_KEYCODES["f11"]) == (256, 257, 292, 300)
    assert (GLFW_KEYCODES["left.shift"], GLFW_KEYCODES["left.control"], GLFW_KEYCODES["right.win"]) == (340, 341, 347)
    assert (MOUSE_GLFW["mouse.left"], MOUSE_GLFW["mouse.right"], MOUSE_GLFW["mouse.middle"]) == (0, 1, 2)
    assert len(set(GLFW_KEYCODES.values())) == len(GLFW_KEYCODES)


# -- privilege ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode,role",
    [
        (RunMode.RULESET_PAUSE, ProcessRole.AGENT),
        (RunMode.RULESET_REALTIME, ProcessRole.AGENT),
        (RunMode.REHEARSAL, ProcessRole.AGENT),
        (RunMode.TEACHER, ProcessRole.TEACHER),
        (RunMode.OFFLINE_SIM, ProcessRole.TEST),
        (RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR),
    ],
)
def test_input_mod_refused_outside_training_and_validation(mode, role):
    tier = TimingTier.REALTIME if mode is RunMode.RULESET_REALTIME else TimingTier.PAUSE
    r = Ruleset.for_mode(mode, role, tier=tier)
    assert not r.allows(Channel.INPUT_MOD)
    with pytest.raises(PrivilegedChannelForbidden):
        r.require(Channel.INPUT_MOD)


@pytest.mark.parametrize("mode,role", [(RunMode.TRAINING, ProcessRole.TRAINER), (RunMode.VALIDATION, ProcessRole.VALIDATOR)])
def test_input_mod_granted_to_training_and_validation(mode, role):
    r = Ruleset.for_mode(mode, role)
    install_ruleset(r)
    b = ModInputBackend(r.require(Channel.INPUT_MOD), transport=object())  # type: ignore[arg-type]
    assert b.input_path == "mod" and b.supports_relative_motion and not b.engaged


def test_backend_needs_the_input_mod_token(rs):
    with pytest.raises(CapabilityError):
        ModInputBackend(rs.require(Channel.COMMANDS), transport=object())  # type: ignore[arg-type]
    with pytest.raises(CapabilityError):
        ModInputBackend(transport=object())  # type: ignore[arg-type]


async def test_client_post_needs_the_token(rs, server):
    c = make_client(server, *client_tokens(rs))  # no INPUT_MOD
    await c.connect()
    try:
        with pytest.raises(PrivilegedChannelForbidden):
            c.post("input.events", {"lease": "x", "events": []})
        with pytest.raises(PrivilegedChannelForbidden):
            await c.call("input.engage", {})
    finally:
        await c.close()


async def test_mod_gate_refusal_reaches_the_backend(rs):
    async with FakePracticeServer() as srv:  # default: remote_input_disabled
        st = Setup(rs, srv)
        with pytest.raises(Exception) as ei:
            await st.backend.start_input()
        assert getattr(ei.value, "code", None) == "remote_input_disabled"
        assert not st.backend.engaged
        await st.client.close()


# -- events ---------------------------------------------------------------------------------------------------------


async def test_keys_look_clicks_and_cursor_reach_the_mod_in_order(rs, server):
    st = await started(rs, server)
    try:
        assert st.backend.engaged and st.mod.phase == "engaged" and st.guard.check().ok
        geo = st.window.geometry()
        async with st.ctl.batch("walk-turn-click") as b:
            b.press("w")
            b.move_relative(30, -5)
            b.move_to(*geo.frame_to_screen(100, 200))  # frame px -> screen pt -> window content pt (50, 100)
            b.tap("mouse.left")
            b.press("left.shift")
            b.tap("mouse.left")  # shift-click: Shift is held in the mod when the click arrives
            b.release("left.shift")
            b.press("mouse.right")
        await st.settle()
        assert evs(st.mod.applied) == [
            ("key", 87, "down"),
            ("look", 30, -5),
            ("cursor", 50.0, 100.0),
            ("button", 0, "down"),
            ("button", 0, "up"),
            ("key", 340, "down"),
            ("button", 0, "down"),
            ("button", 0, "up"),
            ("key", 340, "up"),
            ("button", 1, "down"),
        ]
        # heartbeats list what the controller holds: nothing was reconciled away
        assert st.mod.heartbeats >= 1
        assert st.mod.keys == {87} and st.mod.buttons == {1}
        assert st.backend.held_codes == ([87], [1])
    finally:
        await st.backend.stop_input()
    assert st.mod.phase == "idle" and st.mod.keys == set() and "client: stop" in st.mod.releases


async def test_large_turns_are_split_like_os_motion(rs, server):
    st = await started(rs, server)
    try:
        async with st.ctl.batch("turn") as b:
            b.move_relative(1000, 0)
        await st.settle()
        looks = [e for e in evs(st.mod.applied) if e[0] == "look"]
        assert sum(e[1] for e in looks) == 1000 and max(abs(e[1]) for e in looks) <= st.ctl.max_relative_step
    finally:
        await st.backend.stop_input()


async def test_heartbeat_reconciles_keys_the_client_no_longer_holds(rs, server):
    st = await started(rs, server)
    try:
        st.mod.keys.add(65)  # the mod thinks A is held (e.g. a lost key-up): the next heartbeat releases it
        await st.settle()
        assert ("key", 65, "up") in evs(st.mod.applied) and 65 not in st.mod.keys
    finally:
        await st.backend.stop_input()


async def test_exception_and_cancellation_release_every_held_key(rs, server):
    st = await started(rs, server)
    try:
        with pytest.raises(RuntimeError):
            async with st.ctl.batch("boom") as b:
                b.press("w")
                b.press("mouse.left")
                raise RuntimeError("skill failed")
        await st.settle()
        assert st.mod.keys == set() and st.mod.buttons == set() and st.ctl.held == frozenset()
        assert evs(st.mod.applied)[-2:] in ([("button", 0, "up"), ("key", 87, "up")], [("key", 87, "up"), ("button", 0, "up")])

        async def holds_forever() -> None:
            async with st.ctl.batch("cancelled") as b:
                b.press("d")
                await b.sleep(10)

        t = asyncio.create_task(holds_forever())
        await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await st.settle()
        assert ("key", 68, "up") in evs(st.mod.applied) and st.mod.keys == set()
    finally:
        await st.backend.stop_input()


async def test_cursor_outside_the_window_is_refused_before_sending(rs, server):
    st = await started(rs, server)
    try:
        geo = st.window.geometry()
        x, y, w, h = geo.content_pt
        with pytest.raises(ValueError):
            async with st.ctl.batch("off-window") as b:
                b.move_to(x + w + 5, y)
        assert not any(e["t"] == "cursor" for e in st.mod.applied)
    finally:
        await st.backend.stop_input()


# -- releases on mod-side triggers ---------------------------------------------------------------------------------


async def test_operator_focus_suspends_releases_and_blocks_until_reengaged(rs, server):
    st = await started(rs, server)
    try:
        async with st.ctl.batch("hold") as b:
            b.press("w")
        await st.settle()
        st.mod.suspend("operator_focus")  # the operator clicked into the game window
        await st.settle()
        assert st.suspended == ["operator_focus"] and st.backend.fault is not None
        assert not st.guard.check().ok
        with pytest.raises(FocusLost):
            async with st.ctl.batch("after") as b:
                b.press("a")
        await st.settle()
        assert st.ctl.held == frozenset() and "client: release_to_target" in st.mod.releases
        assert ("key", 65, "down") not in evs(st.mod.applied)
        # no auto re-engage after an operator suspension: only the operator's resume re-engages
        await asyncio.sleep(0.3)
        assert st.backend.fault is not None and st.backend.recoveries == 0
        await st.backend.reengage()
        assert st.guard.check().ok and st.mod.phase == "engaged"
        async with st.ctl.batch("resumed") as b:
            b.press("a")
        await st.settle()
        assert ("key", 65, "down") in evs(st.mod.applied)
    finally:
        await st.backend.stop_input()


async def test_heartbeat_lapse_recovers_after_the_controller_released(rs, server):
    st = await started(rs, server, recover_backoff_s=0.0)
    try:
        async with st.ctl.batch("hold") as b:
            b.press("w")
        await st.settle()
        st.mod.lapse()
        await st.settle()
        assert st.backend.fault_reason == "heartbeat_timeout"
        await asyncio.sleep(0.2)
        assert st.backend.recoveries == 0  # not before the guard reported it (controller still holds W)
        with pytest.raises(FocusLost):
            async with st.ctl.batch("next"):
                pass
        assert st.ctl.held == frozenset()
        for _ in range(40):
            if st.backend.recoveries:
                break
            await asyncio.sleep(0.05)
        assert st.backend.recoveries == 1 and st.backend.fault is None and st.mod.phase == "engaged"
        async with st.ctl.batch("again") as b:
            b.press("w")
        await st.settle()
        assert st.mod.keys == {87}
    finally:
        await st.backend.stop_input()


async def test_mod_denial_latches_a_fault_and_releases(rs, server):
    st = await started(rs, server, enforce=False)  # Python's own denylist off: the mod's deny list answers
    try:
        async with st.ctl.batch("chat") as b:
            b.press("w")
            b.press("t")  # chat key: denied by the mod
        await st.settle()
        assert st.backend.fault is not None and "denied" in st.backend.fault
        with pytest.raises(FocusLost):
            async with st.ctl.batch("after"):
                pass
        await st.settle()
        assert st.mod.keys == set() and st.ctl.held == frozenset()
    finally:
        await st.backend.stop_input()


async def test_lost_session_fails_closed(rs, server):
    st = await started(rs, server)
    try:
        await server.drop_all()  # the game crashed / the oracle closed: the mod released on session close
        await st.settle(0.3)
        assert st.backend.fault is not None
        assert not st.guard.check().ok
        with pytest.raises(FocusLost):
            async with st.ctl.batch("dead"):
                pass
    finally:
        await st.backend.stop_input()


async def test_guard_fails_on_low_fps_stale_frames_and_off_screen_window(rs, server):
    st = await started(rs, server)
    try:
        st.mod.fps = 8.0
        st.guard.min_fps = 20.0  # the macOS rule (a covered, throttled window); off by default on Linux (f9edbe4)
        st.guard.low_fps_s = 0.1
        await st.settle()
        assert st.guard.check().ok  # first low reading starts the clock
        await asyncio.sleep(0.15)
        bad = st.guard.check()
        assert not bad.ok and "fps" in bad.reason
        st.mod.fps = 60.0
        st.mod.last_frame_age_ms = 5000
        await st.settle()
        bad = st.guard.check()
        assert not bad.ok and "rendered" in bad.reason
        st.mod.last_frame_age_ms = 5
        await st.settle()
        assert st.guard.check().ok
        st.window.finder.lister = StaticWindowLister([])  # minimized / another Space
        st.guard._window_checked = None
        bad = st.guard.check()
        assert not bad.ok and "not on screen" in bad.reason
    finally:
        await st.backend.stop_input()


def test_the_low_fps_rule_is_for_macos_window_throttling_only(monkeypatch):
    """Cloud machine 2026-10-22 (Linux, software renderer at ~18 fps): every action failed "renders at 18 fps (< 20)
    while covered"; nothing throttles a window there, and a stalled client is still caught by the frame age."""
    import rsg.shell.mod_input as mi

    monkeypatch.setattr(mi.sys, "platform", "linux")
    assert mi.ModInputGuard(object()).min_fps == 0.0  # type: ignore[arg-type]
    monkeypatch.setattr(mi.sys, "platform", "darwin")
    assert mi.ModInputGuard(object()).min_fps == 20.0  # type: ignore[arg-type]


async def test_second_session_cannot_take_an_engaged_lease(rs, server):
    st = await started(rs, server)
    other = Setup(rs, server)
    try:
        with pytest.raises(Exception) as ei:
            await other.backend.start_input()
        assert getattr(ei.value, "code", None) == "conflict"
    finally:
        await other.backend.stop_input()
        await st.backend.stop_input()


# -- PixelBody wiring -------------------------------------------------------------------------------------------------


class _Covered:
    """A grabber that only ever returns the window's own pixels (the WindowImageGrabber contract)."""

    covered_safe = True

    def __init__(self, render):
        self.render = render

    def grab(self, region_pt):
        return self.render(region_pt)

    def close(self):
        pass


def test_build_pixel_body_refuses_background_input_in_ruleset_runs():
    from rsg.bodies.pixel import build_pixel_body

    r = Ruleset.ruleset_run()
    with pytest.raises((RulesetViolation, PrivilegedChannelForbidden)):
        build_pixel_body(Settings(), r, GameClock(), EventBus(), input_path="mod", backend=object())  # type: ignore[arg-type]


def test_build_pixel_body_refuses_a_screen_grabber_and_a_non_mod_backend(rs):
    from rsg.bodies.pixel import build_pixel_body
    from rsg.shell.fakes import RecordingBackend

    backend = ModInputBackend(rs.require(Channel.INPUT_MOD), transport=object())  # type: ignore[arg-type]
    with pytest.raises(ContractViolation):
        build_pixel_body(Settings(), rs, GameClock(), EventBus(), input_path="mod", backend=backend, grabber=MssGrabber())
    with pytest.raises(ContractViolation):
        build_pixel_body(Settings(), rs, GameClock(), EventBus(), input_path="mod", backend=RecordingBackend())
    with pytest.raises(ValueError):
        build_pixel_body(Settings(), rs, GameClock(), EventBus(), input_path="usb")


async def test_pixel_body_plays_through_the_mod(rs, server, tmp_path, monkeypatch):
    """The PixelBody over the toy client, with every event travelling backend -> fake oracle -> client."""
    from rsg.bodies.pixel import build_pixel_body
    from rsg.bodies.pixel.testing import FAST_FREEZE, FAST_TUNING, FakeClient, gain_for, shared_kit
    from rsg.core.config import PathsConfig
    from rsg.core.latency import LatencyMonitor
    from rsg.shell.fakes import ManualHotkeyListener

    monkeypatch.setenv("RSG_OPERATOR_DIR", str(tmp_path / "operator"))
    kit = shared_kit()
    cl = FakeClient(kit)
    names = {v: k for k, v in GLFW_KEYCODES.items()}
    buttons = {v: k for k, v in MOUSE_GLFW.items()}
    win_info = game_window(content_px=cl.size)
    lister = StaticWindowLister([win_info])

    # the fake mod "applies" each accepted event to the toy client (what the render thread would do)
    original = server.handlers["input.events"]

    def apply(c, a):
        res = original(c, a)
        x0, y0, _, _ = content[0]
        for e in a["events"]:
            if e["t"] == "key":
                cl.on_event("key_down" if e["action"] == "down" else "key_up", (names[e["code"]],))
            elif e["t"] == "button":
                cl.on_event("mouse_down" if e["action"] == "down" else "mouse_up", (buttons[e["button"]],))
            elif e["t"] == "look":
                cl.on_event("move_relative", (e["dx"], e["dy"]))
            elif e["t"] == "cursor":
                cl.on_event("move_to", (x0 + e["x"], y0 + e["y"]))
        return res

    server.handlers["input.events"] = apply
    server.remote_input.window = (int(cl.size[0] / 2), int(cl.size[1] / 2))
    client = make_client(server, *client_tokens(rs, Channel.INPUT_MOD))
    backend = ModInputBackend(rs.require(Channel.INPUT_MOD), transport=client, heartbeat_s=0.05, close_transport=True)
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration"))
    clock = GameClock()
    clock.start()
    bus = EventBus(run_id="mod")
    body = build_pixel_body(
        settings, rs, clock, bus, sources=kit.sources(), backend=backend, lister=lister, grabber=_Covered(cl.render),
        hotkey_listener=ManualHotkeyListener(), latency=LatencyMonitor(), machine_id="test-machine", aim_gain=gain_for(),
        tuning=FAST_TUNING, freeze_tuning=FAST_FREEZE, input_path="mod",
    )
    content = [body.window.geometry().content_pt]
    gate = body.controller.operator_gate
    assert gate is not None and gate.heartbeat.input_path == "mod"
    assert isinstance(body.controller.focus, ModInputGuard)
    await body.start()
    try:
        assert backend.engaged and server.remote_input.phase == "engaged"
        await body.capture()
        yaw0 = cl.yaw
        await body.actuator.turn_counts(200, 0)
        await asyncio.sleep(0.15)  # posted, not awaited: the mod applies it on its next frame
        assert cl.yaw == pytest.approx(yaw0 + 200 * 0.15, abs=0.15 * 2)  # the +1/-1 relock primer nets to zero
        assert server.remote_input.applied, "nothing reached the mod"
        gate.beat("test")
        hb = json.loads((tmp_path / "operator" / "agent_session.json").read_text())
        assert hb["input_path"] == "mod"
    finally:
        await body.stop()
    assert server.remote_input.phase == "idle"


# -- operator daemon ------------------------------------------------------------------------------------------------


def test_daemon_does_not_auto_pause_a_background_session(tmp_path):
    from rsg.shell.operator_daemon import InputEvent, OperatorDaemon
    from rsg.shell.operator_pause import OperatorPause, SessionHeartbeat

    t = [1000.0]
    now = lambda: t[0]  # noqa: E731
    for path, expect_pause in (("mod", False), ("os", True)):
        d = tmp_path / path
        flag = OperatorPause(d / "pause.json", now=now)
        hb = SessionHeartbeat(d / "hb.json", now=now, input_path=path)
        hb.beat("run", force=True)
        daemon = OperatorDaemon(flag, hb, notify=lambda *a: None, now=now, resume_grace_s=0.0)
        daemon.prime()
        st = daemon.on_input(InputEvent("key", False, t[0], keycode=0))
        assert (st is not None and st.paused) is expect_pause, path
        assert flag.is_paused() is expect_pause
    with pytest.raises(ValueError):
        SessionHeartbeat(tmp_path / "x.json", input_path="usb")


# -- window image crop ---------------------------------------------------------------------------------------------


def test_crop_window_image_cuts_the_content_below_the_title_bar():
    win = game_window()  # 640 x 388 pt window, 28 pt title bar, scale 2
    img = np.zeros((int(win.bounds_pt[3] * 2), int(win.bounds_pt[2] * 2), 4), np.uint8)
    img[: 28 * 2] = 200  # title bar
    img[28 * 2 :, :, 0] = 7
    x, y, w, h = win.bounds_pt
    out = crop_window_image(img, win.bounds_pt, (x, y + 28, w, h - 28))
    assert out.shape == (720, 1280, 3) and out.flags["C_CONTIGUOUS"]
    assert (out[:, :, 0] == 7).all() and (out[:, :, 1] == 0).all()
    with pytest.raises(GeometryChanged):
        crop_window_image(img, win.bounds_pt, (x - 10, y, w, h))


async def test_kill_switch_releases_and_disengages_the_mod_for_good(rs, server):
    st = await started(rs, server)
    try:
        async with st.ctl.batch("hold") as b:
            b.press("w")
        await st.settle()
        assert 87 in st.mod.keys
        # the kill switch runs on the hotkey listener's thread
        await asyncio.get_running_loop().run_in_executor(None, st.ctl.kill, "test kill")
        await st.settle()
        assert st.mod.phase == "idle" and not st.mod.keys
        assert not st.backend.engaged and st.backend.fault_reason == "killed"
        assert await st.backend.reengage() is False  # an operator resume does not undo a kill
        assert st.mod.phase == "idle"
    finally:
        await st.backend.stop_input()


async def test_kill_switch_with_nothing_held_still_disengages(rs, server):
    st = await started(rs, server)
    try:
        assert not st.ctl.held
        st.ctl.kill("idle kill")
        await st.settle()
        assert st.mod.phase == "idle" and st.backend.fault_reason == "killed"
    finally:
        await st.backend.stop_input()


async def test_flush_returns_once_the_mod_has_queued_the_turn(rs, server):
    """The instant survey sweep (rsg.bodies.pixel.sweep) grabs the first frame rendered after the
    acknowledgement of a look event instead of sleeping a settle time: flush must not return
    before the mod has the event."""
    import time as _time

    st = await started(rs, server)
    try:
        async with st.ctl.batch("survey.turn") as b:
            b.move_relative(300, 0)
        before = _time.time()
        ack = await st.backend.flush()
        assert ("look", 300, 0) in evs(st.mod.applied)
        assert ack >= before
        assert await st.backend.flush() >= ack  # nothing pending: returns at once
    finally:
        await st.backend.stop_input()
