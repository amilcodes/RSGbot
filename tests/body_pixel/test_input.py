"""InputController: focus check per batch, release on focus loss and on exceptions, max hold,
denylist, Escape reservation, kill, latency recording."""

from dataclasses import dataclass

import pytest

from rsg.core.config import ClientSettingsProfile, InputConfig
from rsg.core.errors import InputDenied, NotConfigured
from rsg.core.events import EventBus, MemorySink
from rsg.core.input_policy import InputPolicy
from rsg.core.latency import Layer, LatencyMonitor
from rsg.core.ruleset import Ruleset
from rsg.core.testing import ManualWall
from rsg.shell.errors import FocusLost, InputKilled
from rsg.shell.events import InputAborted, InputRefused, KeyHoldWatchdog
from rsg.shell.fakes import RecordingBackend, StaticFocusProbe, StaticWindowLister, game_window
from rsg.shell.input import FocusGuard, InputController, Reservation
from rsg.shell.keys import KeyMap, PhysicalDenylist
from rsg.shell.window import GameWindow, WindowFinder


@dataclass
class Rig:
    ctl: InputController
    backend: RecordingBackend
    focus: StaticFocusProbe
    wall: ManualWall
    sink: MemorySink
    latency: LatencyMonitor
    window: GameWindow


def rig(*, max_hold_s: float = 10.0, require_focus: bool = True, enforce: bool = True) -> Rig:
    gw = game_window()
    win = GameWindow(WindowFinder(StaticWindowLister([gw]), InputConfig().window_title_regex), ClientSettingsProfile())
    win.locate()
    probe = StaticFocusProbe()
    probe.focus(gw)
    wall = ManualWall(10.0)

    async def sleep(s: float) -> None:
        wall.advance(s)

    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    lat = LatencyMonitor()
    policy = InputPolicy.for_ruleset(Ruleset.ruleset_run()) if enforce else InputPolicy(enforce=False)
    backend = RecordingBackend()
    ctl = InputController(
        backend,
        denylist=PhysicalDenylist.build(policy, KeyMap.default()),
        focus=FocusGuard(probe, win, require=require_focus),
        max_hold_s=max_hold_s,
        latency=lat,
        publish=bus.publish,
        wall=wall,
        sleep=sleep,
    )
    return Rig(ctl, backend, probe, wall, sink, lat, win)


async def test_batch_presses_and_tracks_held_keys():
    r = rig()
    async with r.ctl.batch("walk") as b:
        b.press("w")
        b.press("w")  # re-assert: no second event
        b.press("mouse.left")
    assert r.backend.kinds() == ["key_down", "mouse_down"]
    assert r.ctl.held == {"w", "mouse.left"} and r.backend.down == {"w", "mouse.left"}
    assert r.latency.summary()[Layer.INPUT_INJECTION.value]["n"] == 1


async def test_focus_loss_aborts_the_batch_and_releases_every_key():
    r = rig()
    async with r.ctl.batch("hold") as b:
        b.press("w")
        b.press("left.shift")
    r.focus.blur()
    with pytest.raises(FocusLost):
        async with r.ctl.batch("next"):
            pytest.fail("the batch body must not run without focus")
    assert r.ctl.held == frozenset()
    # ups go to the game process only, never into the now-focused application's input stream
    assert set(r.backend.target_releases) == {"w", "left.shift"}
    assert "key_up" not in r.backend.kinds()
    ev = r.sink.of(InputAborted)
    assert ev and "focus lost" in ev[-1].reason and set(ev[-1].released) == {"w", "left.shift"}


async def test_focus_loss_during_a_hold_releases_keys():
    r = rig()

    async def sleep_and_blur(s: float) -> None:
        r.wall.advance(s)
        r.focus.blur()

    r.ctl._sleep = sleep_and_blur
    with pytest.raises(FocusLost):
        async with r.ctl.batch("move") as b:
            b.press("w")
            await b.sleep(1.0)
    assert r.ctl.held == frozenset() and r.backend.down == set()


async def test_without_target_support_focus_loss_forgets_held_keys_without_injecting():
    r = rig()
    r.backend.supports_target = False
    async with r.ctl.batch("hold") as b:
        b.press("w")
    r.focus.blur()
    with pytest.raises(FocusLost):
        async with r.ctl.batch("x"):
            pass
    assert r.ctl.held == frozenset()
    assert r.backend.kinds() == ["key_down"]  # nothing injected into another window (GLFW releases on blur)


async def test_any_exception_in_a_batch_releases_every_key():
    r = rig()
    with pytest.raises(RuntimeError):
        async with r.ctl.batch("explodes") as b:
            b.press("w")
            b.press("mouse.right")
            raise RuntimeError("boom")
    assert r.ctl.held == frozenset()
    assert r.backend.down == set()
    assert r.backend.kinds()[-2:] == ["mouse_up", "key_up"]  # reverse press order
    assert any("exception" in e.reason for e in r.sink.of(InputAborted))


async def test_backend_failure_mid_batch_still_releases():
    r = rig()
    r.backend.fail_on = {"mouse_down"}
    with pytest.raises(RuntimeError):
        async with r.ctl.batch("attack") as b:
            b.press("w")
            b.press("mouse.left")
    assert r.ctl.held == frozenset() and "w" not in r.backend.down


async def test_cancellation_releases_keys():
    import asyncio

    r = rig()

    async def hold() -> None:
        async with r.ctl.batch("hold") as b:
            b.press("w")
            await asyncio.sleep(10)

    r.ctl._sleep = asyncio.sleep
    task = asyncio.create_task(hold())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.ctl.held == frozenset()


async def test_max_hold_watchdog_releases_stale_keys():
    r = rig(max_hold_s=2.0)
    async with r.ctl.batch("hold") as b:
        b.press("w")
        b.press("d")
    r.wall.advance(1.5)
    async with r.ctl.batch("reassert") as b:
        b.press("w")  # refreshes w only
    r.wall.advance(1.0)
    released = r.ctl.enforce_max_hold()
    assert released == ["d"] and r.ctl.held == {"w"}
    ev = r.sink.of(KeyHoldWatchdog)
    assert ev and ev[-1].keys == ["d"] and ev[-1].held_s == pytest.approx(2.5)
    assert r.ctl.watchdog_trips == 1


async def test_sleep_inside_a_batch_enforces_the_hold_limit():
    r = rig(max_hold_s=1.0)
    async with r.ctl.batch("long") as b:
        b.press("w")
        await b.sleep(3.0)
    assert "w" not in r.ctl.held and "w" not in r.backend.down


@pytest.mark.parametrize("key,held", [("t", ()), ("slash", ()), ("enter", ()), ("c", ("f3",)), ("n", ("f3",)), ("f1", ()), ("left.win", ())])
async def test_denylist_enforced_at_the_key_level(key: str, held: tuple[str, ...]):
    r = rig()
    with pytest.raises(InputDenied):
        async with r.ctl.batch("deny") as b:
            for h in held:
                b.press(h)
            b.press(key)
    assert key not in r.backend.pressed()
    assert r.ctl.held == frozenset()  # the denied batch released its other keys too
    assert r.sink.of(InputRefused)


async def test_escape_needs_a_reservation_issued_by_this_controller():
    r = rig()
    with pytest.raises(InputDenied):
        async with r.ctl.batch("esc") as b:
            b.tap("escape")
    token = r.ctl.issue_reservation("pause")
    async with r.ctl.batch("esc") as b:
        b.tap("escape", reservation=token)
    assert r.backend.pressed() == ["escape"]
    with pytest.raises(InputDenied):
        r.ctl.issue_reservation("skill")  # not a holder
    with pytest.raises(InputDenied):
        r.ctl.issue_reservation("pause")  # issued once: agent code cannot obtain another
    forged = Reservation("pause")  # same class, same holder: still not this controller's token
    other = rig().ctl.issue_reservation("pause")  # another controller's token
    for bad in (forged, other, object()):
        with pytest.raises(InputDenied):
            async with r.ctl.batch("esc") as b:
                b.tap("escape", reservation=bad)
    assert r.backend.pressed() == ["escape"]


class RaisingProbe(StaticFocusProbe):
    """A focus probe whose window-server call fails."""

    def frontmost_pid(self) -> int | None:
        raise OSError("window server hiccup")


async def test_a_raising_focus_probe_counts_as_focus_lost_and_never_strands_keys():
    r = rig()
    async with r.ctl.batch("hold") as b:
        b.press("w")
        b.press("mouse.left")
    r.ctl.focus.probe = RaisingProbe()
    released = r.ctl.release_all("explicit")  # documented never to raise
    assert set(released) == {"w", "mouse.left"} and r.ctl.held == frozenset()
    assert set(r.backend.target_releases) == {"w", "mouse.left"} and r.backend.down == set()  # ups went to the game only


async def test_refresh_held_keeps_a_long_hold_past_the_watchdog_without_new_events():
    """Live 2026-10-29: under lockstep 200 ticks of a held attack took ~15 s of wall time; the watchdog (10 s) let go of
    the button ~140 ticks in, and hand breaks of stone or cobblestone never ended. A hold re-asserted through
    refresh_held stays down and sends no new input events."""
    r = rig(max_hold_s=2.0)
    async with r.ctl.batch("hold") as b:
        b.press("mouse.left")
    downs = len(r.backend.down)
    for _ in range(5):
        r.wall.advance(1.5)
        r.ctl.refresh_held()
        assert r.ctl.enforce_max_hold() == []
    assert r.ctl.held == frozenset({"mouse.left"}) and len(r.backend.down) == downs
    r.wall.advance(2.5)
    assert r.ctl.enforce_max_hold() == ["mouse.left"]  # without a refresh the watchdog still releases


async def test_a_raising_focus_probe_aborts_batches_and_the_watchdog_and_kill_still_release():
    r = rig(max_hold_s=1.0)
    async with r.ctl.batch("hold") as b:
        b.press("w")
    r.ctl.focus.probe = RaisingProbe()
    with pytest.raises(FocusLost, match="focus probe failed"):
        async with r.ctl.batch("next"):
            pytest.fail("must not run")
    assert r.ctl.held == frozenset() and r.backend.down == set()
    r.ctl.focus.probe = r.focus  # healthy again
    async with r.ctl.batch("hold") as b:
        b.press("d")
    r.ctl.focus.probe = RaisingProbe()
    r.wall.advance(2.0)
    assert r.ctl.enforce_max_hold() == ["d"] and r.backend.down == set()
    r.ctl.focus.probe = r.focus
    async with r.ctl.batch("hold") as b:
        b.press("a")
    r.ctl.focus.probe = RaisingProbe()
    assert r.ctl.kill("operator") == ["a"] and r.ctl.killed and r.backend.down == set()


async def test_an_exception_in_the_release_path_still_forgets_nothing_silently():
    r = rig()
    async with r.ctl.batch("hold") as b:
        b.press("w")
        b.press("s")
    r.backend.fail_on = {"key_up"}
    released = r.ctl.release_all("explicit")
    assert set(released) == {"w", "s"} and r.ctl.held == frozenset()  # tried every key, raised nothing


async def test_a_backend_without_delta_fields_cannot_turn_the_camera():
    r = rig()
    r.backend.supports_relative_motion = False
    assert not r.ctl.supports_relative_motion
    with pytest.raises(NotConfigured):
        async with r.ctl.batch("turn") as b:
            b.move_relative(10, 0)
    assert "move_relative" not in r.backend.kinds()


async def test_relative_moves_are_split_into_bounded_steps():
    r = rig()
    async with r.ctl.batch("turn") as b:
        b.move_relative(1000, -150)
    steps = [e[1] for e in r.backend.events if e[0] == "move_relative"]
    assert all(abs(dx) <= 400 and abs(dy) <= 400 for dx, dy in steps)
    assert r.backend.relative_total() == (1000, -150)


async def test_kill_disables_all_further_input():
    r = rig()
    async with r.ctl.batch("hold") as b:
        b.press("w")
    released = r.ctl.kill("operator")
    assert released == ["w"] and r.backend.down == set()
    assert r.ctl.killed
    with pytest.raises(InputKilled):
        async with r.ctl.batch("after"):
            pass


async def test_focus_check_can_be_disabled_by_config():
    r = rig(require_focus=False)
    r.focus.blur()
    async with r.ctl.batch("ok") as b:
        b.press("w")
    assert r.ctl.held == {"w"}


async def test_watchdog_task_releases_on_focus_loss():
    import asyncio

    r = rig()
    async with r.ctl.batch("hold") as b:
        b.press("w")
    r.focus.blur()
    calls = 0

    async def tick(s: float) -> None:
        nonlocal calls
        calls += 1
        if calls > 2:
            raise asyncio.CancelledError
        r.wall.advance(s)

    r.ctl._sleep = tick
    with pytest.raises(asyncio.CancelledError):
        await r.ctl.run_watchdog(0.25)
    assert r.ctl.held == frozenset()


async def test_chord_holds_and_releases_in_order():
    from rsg.core.input_policy import Chord
    from rsg.shell.keys import chord_plan

    r = rig()
    async with r.ctl.batch("chord") as b:
        b.chord(chord_plan(Chord.F3_B, KeyMap.default()))
    assert r.backend.events == [("key_down", ("f3",)), ("key_down", ("b",)), ("key_up", ("b",)), ("key_up", ("f3",))]


async def test_move_to_records_the_cursor():
    r = rig()
    async with r.ctl.batch("cursor") as b:
        b.move_to(120.5, 300.0)
    assert r.ctl.cursor_pt == (120.5, 300.0)


async def test_a_pinned_crouch_is_pressed_by_every_batch_and_only_safety_releases_it():
    """Live 2026-10-14: crouch mode on, yet the game walked at full speed (two falls). A pinned key is re-sent by every
    batch (re-syncing a client that dropped it), survives hold_only, the motor's release and the max-hold watchdog, and
    is released only by the safety paths and unpin."""
    r = rig(enforce=False)
    r.ctl.pin("left.shift")
    async with r.ctl.batch("first"):
        pass
    async with r.ctl.batch("second") as b:
        b.hold_only({"w"}, {"w", "a", "s", "d", "left.shift"})
    assert [e for e in r.backend.events if e == ("key_down", ("left.shift",))] == [("key_down", ("left.shift",))] * 2
    assert "left.shift" in r.ctl.held and "left.shift" in r.backend.down
    r.ctl.release_all(keep_pinned=True)
    assert r.ctl.held == {"left.shift"}
    r.wall.advance(60.0)
    assert r.ctl.enforce_max_hold() == []
    r.ctl.release_all("operator pause while keys were held")
    assert r.ctl.held == frozenset() and "left.shift" not in r.backend.down
    async with r.ctl.batch("after the pause"):
        pass
    assert "left.shift" in r.backend.down
    r.ctl.unpin("left.shift")
    assert "left.shift" not in r.backend.down and r.ctl.held == frozenset()
