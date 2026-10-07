"""Pause ownership: motor resumes only the pauses it took itself.

An alarm, thinking or operator pause belongs to its owner (rsg.core.clock: nobody else pauses
or resumes the game). A primitive that finds the world paused by someone else stops with
``core.world_paused`` and leaves the world paused; ``set_fov`` uses an existing pause as it
is and never ends it.
"""

from rsg.bodies.sim.testkit import flat_world
from rsg.core.clock import PauseReason
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Facing
from rsg.motor import Stepper


async def test_an_alarm_pause_during_walk_to_is_not_resumed(rig):
    w = flat_world(seed=1, half=30)
    r = await rig(w)
    mc = r.mc
    original, original_wait = mc.body.move, mc.body.wait_ticks
    calls = {"n": 0}

    async def after_advance(res):
        calls["n"] += 1
        if calls["n"] == 2:
            await r.h.pause.pause(PauseReason.ALARM)  # the supervisor's alarm pause
        return res

    async def move_then_alarm(keys, ticks):
        return await after_advance(await original(keys, ticks))

    async def wait_then_alarm(ticks):  # the continuous gait holds the keys and lets ticks pass
        return await after_advance(await original_wait(ticks))

    mc.body.move = move_then_alarm
    mc.body.wait_ticks = wait_then_alarm
    res = await r.m.move.walk_to((0.5, 20.5))
    assert not res.ok and res.reason == "core.world_paused", res
    assert r.h.clock.paused  # the alarm's pause is still in force
    assert r.h.pause.accountant.pause_count == 1 and r.h.pause.accountant.records == []  # its record is still open
    out = res.to_outcome(r.ctx.call)
    assert out.status is OutcomeStatus.FAILED and out.reason == "core.world_paused"
    assert calls["n"] == 2  # nothing moved after the pause


async def test_a_stepping_primitive_refuses_a_foreign_pause(rig):
    r = await rig(flat_world(seed=2))
    await r.h.pause.pause(PauseReason.THINK_ARBITER)
    yaw0 = r.player.yaw
    res = await r.m.aim.look_to(Facing(60.0, 10.0))
    assert not res.ok and res.reason == "core.world_paused"
    assert r.h.clock.paused and r.player.yaw == yaw0


async def test_cancellation_is_checked_before_resuming(rig):
    r = await rig(flat_world(seed=3))
    r.ctx.cancel.cancel("core.cancelled")
    res = await r.m.move.walk_to((5.5, 5.5))
    assert not res.ok and res.reason == "core.cancelled"


async def test_own_move_pause_check_pauses_are_still_resumed(rig):
    r = await rig(flat_world(seed=4))
    res = await r.m.aim.look_to(Facing(45.0, 20.0))
    assert res.ok and res.data["pauses"] >= 1
    assert not r.h.clock.paused and not r.mc.own_pause
    # a body call after a step resumes our own pause and carries on
    st = Stepper(r.mc)
    await st.step(lambda: r.mc.body.look(5.0, 0.0))
    assert r.h.clock.paused and r.mc.own_pause
    await r.mc.wait(1)
    assert not r.h.clock.paused and not r.mc.own_pause


async def test_set_fov_never_ends_a_pause_it_did_not_take(rig):
    r = await rig(flat_world(seed=5))
    await r.h.pause.pause(PauseReason.OPERATOR)
    res = await r.m.settings.set_fov(30)
    assert res.ok  # UNVERIFIED without a FOV reading, but the widgets were clicked
    assert r.h.clock.paused  # the operator's pause is still in force
    assert r.h.pause.accountant.records == []  # and its record was not closed by set_fov
    await r.h.pause.resume()
    assert r.h.pause.accountant.records[0].reason is PauseReason.OPERATOR
