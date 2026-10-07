"""Instant multi-view sweeps (rsg.motor.sweep.quick_sweep): turn, grab, analyse later.

Live S1 2026-10-07 (attempt 162022): every multi-view look was a closed-loop look plus a full capture
per view, ~1 s of wall time per view with the world running. The sweep now freezes the world (TRAINING:
the think-pause actuator freezes ticks), turns and grabs every view, unfreezes, and only then runs
perception on the stored frames. Without a quick-view port the caller's closed loop runs (None).
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim.testkit import flat_world
from rsg.core.observation import ObsChannel
from rsg.core.units import Facing
from rsg.motor.sweep import QUICK_VIEWS_EXTRA, quick_sweep, ring


class FakePort:
    """Records the order of turns and reads, and whether the world was paused at each."""

    def __init__(self, rig: Any) -> None:
        self.rig = rig
        self.log: list[tuple[str, Any, bool]] = []

    async def view(self, dyaw: float, dpitch: float) -> Any:
        self.log.append(("view", (round(dyaw, 1), round(dpitch, 1)), self.rig.ctx.clock.paused))
        return {"n": len(self.log)}

    async def read(self, frame: Any, channels: frozenset[ObsChannel]) -> Any:
        self.log.append(("read", sorted(c.value for c in channels), self.rig.ctx.clock.paused))
        return await self.rig.ctx.body.capture()


async def test_turns_then_reads_and_no_perception_between_turns(rig):
    r = await rig(flat_world(seed=1))
    port = FakePort(r)
    r.ctx.extras[QUICK_VIEWS_EXTRA] = port
    sw = await quick_sweep(r.mc, ring(0.0, 10.0, 8), start=Facing(0.0, 0.0))
    assert sw is not None and len(sw.views) == 8
    kinds = [k for k, _, _ in port.log]
    assert kinds == ["view"] * 8 + ["read"] * 8  # every view grabbed before any perception
    assert [a for k, a, _ in port.log if k == "view"] == [(0.0, 10.0)] + [(45.0, 0.0)] * 7  # relative turns from the start facing
    assert all(v.snap is not None for v in sw.views)
    assert sw.views[3].commanded == Facing(135.0, 10.0)


async def test_think_pauses_that_freeze_ticks_freeze_the_sweep_and_perception_runs_after(rig):
    r = await rig(flat_world(seed=1))
    port = FakePort(r)
    r.ctx.extras[QUICK_VIEWS_EXTRA] = port
    actions: list[str] = []

    class TickFreeze:
        """The TRAINING think-pause actuator (rsg.live.operator.TickFreezePauser) as the sweep sees it."""

        variant_label = "tick_freeze"

        async def pause(self, variant: Any = None) -> Any:
            actions.append("freeze")

        async def resume(self) -> Any:
            actions.append("unfreeze")

        async def confirm_paused(self) -> bool:
            return True

        async def confirm_running(self) -> bool:
            return True

    r.ctx.pause.actuator = TickFreeze()
    sw = await quick_sweep(r.mc, ring(90.0, 5.0, 4), start=Facing(90.0, 5.0))
    assert sw is not None and sw.frozen
    assert actions == ["freeze", "unfreeze"]
    assert [p for k, _, p in port.log if k == "view"] == [True] * 4  # turned and grabbed while frozen
    assert [p for k, _, p in port.log if k == "read"] == [False] * 4  # analysed with the world running again
    # this fake never turns the camera: every frozen view reads the start facing, as if the client
    # dropped look events while frozen; later sweeps then run with the world going
    assert sw.mismatched == 3 and port.freeze_ok is False
    sw2 = await quick_sweep(r.mc, ring(90.0, 5.0, 4), start=Facing(90.0, 5.0))
    assert sw2 is not None and not sw2.frozen and actions == ["freeze", "unfreeze"]


async def test_the_esc_menu_pause_is_never_used_for_a_sweep(rig):
    """The Esc menu swallows look events: with any other pause actuator the sweep runs unfrozen."""
    r = await rig(flat_world(seed=1))
    port = FakePort(r)
    r.ctx.extras[QUICK_VIEWS_EXTRA] = port
    sw = await quick_sweep(r.mc, ring(0.0, 0.0, 4), start=Facing(0.0, 0.0))
    assert sw is not None and not sw.frozen
    assert not any(p for k, _, p in port.log if k == "view")


async def test_without_a_port_the_caller_keeps_its_closed_loop(rig):
    r = await rig(flat_world(seed=1))
    assert await quick_sweep(r.mc, ring(0.0, 0.0, 4)) is None


async def test_instant_sweep_keeps_the_direct2_scan_contract(rig):
    """``instant_sweep(mc, yaws, pitch) -> [(yaw, pitch, frame, f3)]`` with the facing restored
    (docs/DIRECT_V2.md section 3): through the port in one sweep (the restoring turn is one more view),
    and through closed-loop looks on a body without a port."""
    from rsg.motor.sweep import instant_sweep

    r = await rig(flat_world(seed=1))
    port = FakePort(r)
    r.ctx.extras[QUICK_VIEWS_EXTRA] = port
    rows = await instant_sweep(r.mc, [0.0, 90.0, 180.0, -90.0], 10.0)
    assert len(rows) == 4 and all(len(row) == 4 and row[3] is not None for row in rows)
    assert [k for k, _, _ in port.log].count("view") == 5  # four views and the turn back
    r2 = await rig(flat_world(seed=1))
    rows2 = await instant_sweep(r2.mc, [0.0, 90.0, 180.0, -90.0], 10.0)
    assert [round(y) for y, _, _, _ in rows2] == [0, 90, 180, -90]
    assert r2.player.yaw % 360.0 == pytest.approx(0.0, abs=1.0)  # restored


class _TickFreeze:
    variant_label = "tick_freeze"

    def __init__(self, actions: list[str]) -> None:
        self.actions = actions

    async def pause(self, variant: Any = None) -> Any:
        self.actions.append("freeze")

    async def resume(self) -> Any:
        self.actions.append("unfreeze")

    async def confirm_paused(self) -> bool:
        return True

    async def confirm_running(self) -> bool:
        return True


class TurningPort:
    """Turns the sim player for real; view ``late`` is grabbed before its turn lands (a slow frame)."""

    def __init__(self, rig: Any, late: int) -> None:
        self.rig, self.late, self.n = rig, late, 0

    async def view(self, dyaw: float, dpitch: float) -> Any:
        body, pl = self.rig.ctx.body, self.rig.player
        self.n += 1

        def turn() -> None:  # the client applies the counts on the render thread, frozen or not
            pl.yaw = (pl.yaw + dyaw) % 360.0
            pl.pitch = max(-90.0, min(90.0, pl.pitch + dpitch))

        if self.n == self.late:
            frame = await body.capture()
            turn()
            return frame
        turn()
        return await body.capture()

    async def read(self, frame: Any, channels: frozenset[ObsChannel]) -> Any:
        return frame


async def test_a_world_the_motor_itself_left_frozen_stays_frozen_for_the_sweep(rig):
    """Adversarial review 2026-10-07: in TRAINING the aim / walk primitives end with the world frozen by
    their own move-pause-check; the sweep used to resume it (game time spent, turns visible) and turn
    with the world running. It now turns inside that freeze and leaves it as it was."""
    r = await rig(flat_world(seed=1))
    port = FakePort(r)
    r.ctx.extras[QUICK_VIEWS_EXTRA] = port
    actions: list[str] = []
    r.ctx.pause.actuator = _TickFreeze(actions)
    await r.ctx.pause.pause(__import__("rsg.core.clock", fromlist=["PauseReason"]).PauseReason.AIM_CHECK)
    r.mc.own_pause = True
    actions.clear()
    sw = await quick_sweep(r.mc, ring(0.0, 0.0, 4), start=Facing(0.0, 0.0))
    assert sw is not None and sw.frozen
    assert actions == []  # neither resumed nor re-frozen
    assert [p for k, _, p in port.log if k == "view"] == [True] * 4
    assert r.ctx.clock.paused and r.mc.own_pause


async def test_a_foreign_pause_stops_the_sweep(rig):
    r = await rig(flat_world(seed=1))
    r.ctx.extras[QUICK_VIEWS_EXTRA] = FakePort(r)
    r.ctx.pause.actuator = _TickFreeze([])
    await r.ctx.pause.pause(__import__("rsg.core.clock", fromlist=["PauseReason"]).PauseReason.AIM_CHECK)
    r.mc.own_pause = False
    from rsg.motor.context import MotorAbort

    with pytest.raises(MotorAbort):
        await quick_sweep(r.mc, ring(0.0, 0.0, 4), start=Facing(0.0, 0.0))
    assert r.ctx.clock.paused  # never resumed


async def test_one_mismatched_view_does_not_turn_the_freeze_off(rig):
    """One slow frame (or one F3 misread) is not a client that ignores frozen look events."""
    r = await rig(flat_world(seed=1))
    port = TurningPort(r, late=3)
    r.ctx.extras[QUICK_VIEWS_EXTRA] = port
    r.ctx.pause.actuator = _TickFreeze([])
    s0 = await r.mc.snap(__import__("rsg.motor.context", fromlist=["F3"]).F3)
    sw = await quick_sweep(r.mc, ring(s0.facing.yaw, 0.0, 8), start=s0.facing)
    assert sw is not None and sw.frozen and sw.mismatched == 1
    assert getattr(port, "freeze_ok", True) is True
