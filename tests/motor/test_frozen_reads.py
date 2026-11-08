"""Frozen reads under the TRAINING tick freeze (MotorConfig.freeze_reads; rsg.motor.context module docstring).

Live 2026-10-09 (Direct v2, attempt 20261009-024230, tick-freeze think pauses): every read of a staircase
slice ran with the world going (~250 captures of ~100 ms per 400-tick slice, 1-3 blocks). With the tick
freeze nothing covers the view, so the move-pause-check acts, freezes and only then reads, turns are made
with the world kept frozen (the practice mod's exact turn through the quick-view port), the dig primitives
read frozen whenever no key is held, and a frozen read the world has not moved since is used again. The
Esc menu keeps its order (act, read while running, pause).
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.body import KeyState, LookMode
from rsg.core.clock import PauseReason
from rsg.core.units import BlockPos, Facing
from rsg.motor import MotorConfig, Stepper
from rsg.motor.geometry import overhead_cells, underfoot_cells
from rsg.motor.primitives.blocks import CellState, probe_cell

PICK = "minecraft:iron_pickaxe"


def record(r: Any) -> list[tuple[str, bool]]:
    """(event, world paused) for every capture, turn, freeze and unfreeze of the rig."""
    log: list[tuple[str, bool]] = []
    body, w = r.h.body, r.world
    cap, look = body.capture, body.look

    async def capture() -> Any:
        log.append(("capture", w.paused))
        return await cap()

    async def look_(*a: Any, **k: Any) -> Any:
        log.append(("look", w.paused))
        return await look(*a, **k)

    body.capture, body.look = capture, look_
    act = r.ctx.pause.actuator
    p, q = act.pause, act.resume

    async def pause(variant: Any = None) -> Any:
        log.append(("freeze", w.paused))
        return await p(variant)

    async def resume() -> Any:
        log.append(("unfreeze", w.paused))
        return await q()

    act.pause, act.resume = pause, resume
    port = r.ctx.extras.get("quick_views")
    if port is not None:
        t = port.turn

        async def turn(dyaw: float, dpitch: float) -> Any:
            log.append(("port turn", w.paused))
            return await t(dyaw, dpitch)

        port.turn = turn
    return log


def stone_world(seed: int = 6):
    w = flat_world(seed=seed)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    give(w, (PICK, 1))
    return w


# --- the move-pause-check order --------------------------------------------------------------------------------------


async def test_tick_freeze_step_acts_then_freezes_then_reads(rig):
    """A step whose action needs ticks: resume, act with the world going, freeze, and only then capture."""
    r = await rig(flat_world(seed=1), think_pause="tick_freeze")
    mc = r.mc
    log = record(r)
    async with Stepper(mc) as st:
        s = await st.step(lambda: mc.wait(2))
        assert r.world.paused and s.position is not None
        s = await st.step(lambda: mc.wait(1))
    assert not r.world.paused and not mc.own_pause
    events = [e for e, _ in log]
    assert events == ["freeze", "capture", "unfreeze", "freeze", "capture", "unfreeze"]
    assert all(paused for e, paused in log if e == "capture")  # every check read with the world frozen
    assert st.pauses == 2


async def test_esc_menu_step_keeps_reading_before_the_pause(rig):
    """The Esc menu covers F3: act, capture with the world running, then pause (unchanged)."""
    r = await rig(flat_world(seed=1))
    mc = r.mc
    log = record(r)
    async with Stepper(mc) as st:
        await st.step(lambda: mc.wait(2))
        await st.step(lambda: mc.wait(1))
    assert [e for e, _ in log] == ["capture", "freeze", "unfreeze", "capture", "freeze", "unfreeze"]
    assert not any(paused for e, paused in log if e == "capture")


async def test_freeze_reads_off_restores_the_old_order_under_the_tick_freeze(rig):
    r = await rig(flat_world(seed=1), think_pause="tick_freeze", config=MotorConfig(freeze_reads=False))
    mc = r.mc
    log = record(r)
    async with Stepper(mc) as st:
        await st.step(lambda: mc.wait(2))
    assert [e for e, _ in log] == ["capture", "freeze", "unfreeze"]
    assert not mc.tick_freeze


async def test_look_to_turns_and_reads_with_the_world_kept_frozen(rig):
    """Every turn is the port's exact turn made while frozen, every read frozen: one freeze for the whole
    look, no game time even with captures that cost ticks while the world runs, and the world runs
    again afterwards."""
    r = await rig(flat_world(seed=1, idle_ticks_per_capture=2), think_pause="tick_freeze")
    log = record(r)
    t0 = r.world.tick
    res = await r.m.aim.look_to(Facing(73.0, 21.0), tol_deg=0.3)
    assert res.ok, res
    assert r.world.tick == t0  # not one tick of game time
    events = [e for e, _ in log]
    assert events[0] == "freeze" and events.count("freeze") == 1 and events[-1] == "unfreeze"
    assert "look" not in events and events.count("port turn") >= 1  # never the body's look (it refuses a paused world)
    assert all(paused for e, paused in log if e in ("capture", "port turn"))
    assert not r.world.paused and not r.mc.own_pause


async def test_the_esc_menu_look_is_unchanged(rig):
    """Menu pauses: turn and read with the world going, then pause; the body's own look."""
    r = await rig(flat_world(seed=1))
    log = record(r)
    res = await r.m.aim.look_to(Facing(73.0, 21.0), tol_deg=0.3)
    assert res.ok, res
    events = [e for e, _ in log]
    assert "port turn" not in events and events.count("look") >= 1
    assert not any(paused for e, paused in log if e in ("capture", "look"))
    for a, b in zip(events, events[1:]):
        if a == "look":
            assert b == "capture"  # read before the menu covers F3


async def test_without_a_turning_port_turns_run_and_the_reads_stay_frozen(rig):
    """No quick-view port (OS input): the turn is made with the world going, the freeze follows it."""
    r = await rig(flat_world(seed=1), think_pause="tick_freeze")
    del r.ctx.extras["quick_views"]
    log = record(r)
    res = await r.m.aim.look_to(Facing(-40.0, 10.0), tol_deg=0.3)
    assert res.ok, res
    assert not r.mc.turns_while_frozen
    assert any(e == "look" for e, _ in log)
    assert all(not paused for e, paused in log if e == "look")
    assert all(paused for e, paused in log if e == "capture")
    events = [e for e, _ in log]
    for k, e in enumerate(events):
        if e == "look":
            assert events[k + 1] == "freeze"  # act, freeze, then read


async def test_a_frozen_turn_that_never_shows_switches_frozen_turns_off(rig):
    """A client that drops look events while frozen (never seen live: the instant sweep's frozen views
    land): after two misses turns run with the world going, here and for later sweeps (freeze_ok)."""
    r = await rig(flat_world(seed=1), think_pause="tick_freeze")
    port = r.ctx.extras["quick_views"]

    async def dropped(dyaw: float, dpitch: float) -> float:
        return 0.0  # the turn is lost

    port.turn = dropped
    res = await r.m.aim.look_to(Facing(60.0, 0.0), tol_deg=0.3)
    assert res.ok, res  # converged with the body's turns once frozen turns were given up
    assert r.mc.frozen_turn_misses >= 2 and r.mc.frozen_turns_off is not None
    assert port.freeze_ok is False and not r.mc.turns_while_frozen


# --- the dig primitives ------------------------------------------------------------------------------------------------


async def test_break_reads_frozen_except_while_attack_is_held(rig):
    """Every read of a break is frozen except the checks while attack is held (breaking needs ticks)."""
    r = await rig(stone_world(), think_pause="tick_freeze")
    w = r.world
    holding: list[bool] = []
    cap = r.h.body.capture

    async def capture() -> Any:
        holding.append(w.player.attack_held)
        log.append(("capture", w.paused))
        return await cap()

    log = record(r)
    r.h.body.capture = capture
    res = await r.m.blocks.break_target(BlockPos(0, 69, 2), tool=PICK)
    assert res.ok, res
    caps = [p for e, p in log if e == "capture"]
    assert len(caps) == len(holding)
    for held, paused in zip(holding, caps):
        assert paused is (not held), (held, paused)  # frozen exactly when no key is held
    assert any(holding) and not w.paused and not r.mc.own_pause  # the scope resumed the world


async def test_probe_from_view_classifies_without_turning(rig):
    """After a break the crosshair still looks through the opened cell: its probe is the read in hand."""
    r = await rig(stone_world(), think_pause="tick_freeze")
    cell = BlockPos(0, 69, 2)
    res = await r.m.blocks.break_target(cell, tool=PICK)
    assert res.ok
    yaw, pitch = r.player.yaw, r.player.pitch
    log = record(r)
    async with r.mc.frozen_reads():
        p = await probe_cell(r.mc, cell)
        p2 = await probe_cell(r.mc, cell)
    assert p.state is CellState.EMPTY and p2.state is CellState.EMPTY
    assert (r.player.yaw, r.player.pitch) == (yaw, pitch)  # no re-aim
    assert [e for e, _ in log].count("capture") == 1  # the second probe reused the frozen read
    assert r.mc.reused_reads >= 1


async def test_a_turn_makes_the_frozen_read_stale(rig):
    r = await rig(flat_world(seed=1), think_pause="tick_freeze")
    mc = r.mc
    async with mc.frozen_reads():
        s1 = await mc.read()
        assert mc.current() is s1
        await mc.look(30.0, 0.0, LookMode.REL)  # the port's frozen turn
        assert r.world.paused and mc.current() is None
        s2 = await mc.read()
        assert s2 is not s1 and s2.facing is not None and abs(s2.facing.yaw - s1.facing.yaw) > 20
    assert not r.world.paused


async def test_reads_are_never_reused_outside_the_tick_freeze(rig):
    r = await rig(flat_world(seed=1))
    mc = r.mc
    async with mc.frozen_reads():
        s1 = await mc.read()
        assert not r.world.paused and mc.current() is None
        assert (await mc.read()) is not s1


async def test_the_hotbar_tap_and_its_check_run_with_the_world_going(rig):
    """A hotbar tap needs a client tick: select() leaves the frozen scope for it."""
    w = flat_world(seed=1)
    give(w, ("minecraft:cobblestone", 8), (PICK, 1))
    r = await rig(w, think_pause="tick_freeze")
    log = record(r)
    from rsg.motor.primitives.items import select

    async with r.mc.frozen_reads():
        s0 = await r.mc.read()
        assert r.world.paused and s0.selected_slot is not None
        res = await select(r.mc, PICK, any_variant=True)
    assert res.ok, res
    assert res.data["slot"] != s0.selected_slot  # a tap was needed
    i = max(k for k, (e, _) in enumerate(log) if e == "unfreeze")
    assert all(not paused for e, paused in log[i + 1 :] if e == "capture")


async def test_a_foreign_pause_stops_the_scope_and_stays(rig):
    r = await rig(stone_world(), think_pause="tick_freeze")
    await r.h.pause.pause(PauseReason.THINK_ARBITER)
    res = await r.m.move.staircase_down(65, "south", tool=PICK)
    assert not res.ok and res.reason == "core.world_paused"
    assert r.h.clock.paused and not r.mc.own_pause


async def test_a_cancelled_call_still_leaves_the_world_running(rig):
    """The scope resumes its freeze on the way out of a cancellation (no frozen world leaks out of a call)."""
    r = await rig(flat_world(seed=1), think_pause="tick_freeze")
    mc = r.mc
    from rsg.motor.context import MotorAbort

    with pytest.raises(MotorAbort):
        async with mc.frozen_reads():
            await mc.read()
            assert r.world.paused
            r.ctx.cancel.cancel("core.cancelled")
            mc.check_cancel()
    assert not r.world.paused and not mc.own_pause


async def test_a_lost_lease_is_never_resumed_by_the_scope(rig):
    r = await rig(flat_world(seed=1), think_pause="tick_freeze")
    mc = r.mc
    with pytest.raises(RuntimeError):
        async with mc.frozen_reads():
            await mc.read()
            assert r.world.paused
            r.lease.release()  # preempted while frozen: the new owner decides
            raise RuntimeError("preempted")
    assert r.world.paused


# --- the staircase -------------------------------------------------------------------------------------------------------


def _removals(w: Any) -> list[tuple[BlockPos, Any]]:
    log: list[tuple[BlockPos, Any]] = []
    air = w.blocks.AIR

    def on_change(x: int, y: int, z: int, old: Any, new: Any) -> None:
        if new == air and old != air:
            p = w.player
            log.append((BlockPos(x, y, z), (p.x, p.y, p.z)))

    w.store(w.player.dim).change_listeners.append(on_change)
    return log


async def test_staircase_down_digs_the_same_cells_frozen_or_not(rig):
    """The same steps, cells and end cell as with menu pauses, never underfoot or overhead, the world
    running at the end; with captures that cost game time while the world runs, far fewer ticks."""
    from rsg.core.units import Vec3

    out = {}
    for think_pause in ("menu", "tick_freeze"):
        w = stone_world()
        w.config = w.config.model_copy(update={"idle_ticks_per_capture": 2})
        removed = _removals(w)
        r = await rig(w, think_pause=think_pause)
        t0 = w.tick
        res = await r.m.move.staircase_down(63, "south", tool=PICK)
        assert res.ok, res
        assert int(r.player.y) == 63 and res.data["steps"] == 7
        for cell, feet in removed:
            f = Vec3(*feet)
            assert cell not in underfoot_cells(f, 0.6) and cell not in overhead_cells(f, 0.6, 1.8)
        assert w.block_name(w.player.dim, 0, 69, 0) == "minecraft:stone"  # never straight down
        assert not w.paused and not r.mc.own_pause
        out[think_pause] = (sorted({(c.x, c.y, c.z) for c, _ in removed}), (int(r.player.x // 1), int(r.player.y), int(r.player.z // 1)), w.tick - t0, r.mc)
    menu, frozen = out["menu"], out["tick_freeze"]
    assert frozen[0] == menu[0] and frozen[1] == menu[1]
    mc = frozen[3]
    assert mc.read_freezes > 0 and mc.reused_reads > 0 and mc.frozen_turns > 0 and mc.frozen_turns_off is None
    assert frozen[2] < 0.5 * menu[2], (frozen[2], menu[2])


async def test_staircase_stops_on_lava_under_the_tick_freeze(rig):
    w = stone_world(seed=8)
    set_block(w, 0, 66, 4, "minecraft:lava")
    r = await rig(w, think_pause="tick_freeze")
    res = await r.m.move.staircase_down(55, "south", tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_exposed", "motor.lava_ahead")
    assert r.player.health == 20 and r.player.fire_ticks == 0
    assert not w.paused


async def test_keys_held_are_never_frozen(rig):
    """The freeze releases every key: a read with a key held runs with the world going."""
    r = await rig(flat_world(seed=1), think_pause="tick_freeze")
    mc = r.mc
    async with mc.frozen_reads():
        async with mc.holding(KeyState(sneak=True)):
            await mc.snap()
            assert not r.world.paused
        await mc.snap()
        assert r.world.paused


async def _dig_both(rig: Any, build: Any, run: Any) -> dict[str, Any]:
    from rsg.core.units import Vec3

    out: dict[str, Any] = {}
    for think_pause in ("menu", "tick_freeze"):
        w = build()
        removed = _removals(w)
        r = await rig(w, think_pause=think_pause)
        res = await run(r)
        for cell, feet in removed:
            f = Vec3(*feet)
            assert cell not in underfoot_cells(f, 0.6) and cell not in overhead_cells(f, 0.6, 1.8)
        assert not w.paused and not r.mc.own_pause
        out[think_pause] = (res.ok, res.reason, sorted({(c.x, c.y, c.z) for c, _ in removed}), (int(r.player.x // 1), int(r.player.y), int(r.player.z // 1)))
    return out


async def test_staircase_up_digs_the_same_frozen_or_not(rig):
    def hill():
        w = flat_world(seed=10)
        fill(w, -6, 70, 2, 6, 80, 14, "minecraft:stone")
        fill(w, -6, 72, -6, 6, 72, 1, "minecraft:stone")  # roofed start
        give(w, (PICK, 1))
        return w

    out = await _dig_both(rig, hill, lambda r: r.m.move.staircase_up(74, "south", tool=PICK))
    assert out["menu"][0] and out["menu"] == out["tick_freeze"]


async def test_trench_tunnel_frozen_digs_exactly_its_cells(rig):
    """Netherrack breaks in ~2 ticks with an iron pickaxe. Without vanilla's 5-tick break cooldown the sim let the
    4-tick hold checks dig the block behind each target too (the menu arm dug a third column and one cell past the
    end: DECISIONS 2026-10-09 [dig-speed]); with it (2026-11-08) a held attack waits 5 ticks after a break, so both
    arms dig exactly their cells, as the client does."""
    from rsg.core.units import Dimension

    def nether():
        w = flat_world(seed=15, dim=Dimension.NETHER, floor="minecraft:netherrack")
        fill(w, -6, 70, 1, 6, 74, 14, "minecraft:netherrack")
        give(w, (PICK, 1))
        return w

    out = await _dig_both(rig, nether, lambda r: r.m.move.tunnel("south", 5, tool=PICK))
    walk = {(0, y, z) for y in (70, 71) for z in range(1, 6)}
    trench = {(1, y, z) for y in (69, 70, 71) for z in range(0, 5)} - {(1, 70, 0), (1, 71, 0)}  # air above the start floor
    frozen = set(out["tick_freeze"][2])
    assert out["tick_freeze"][0] and frozen == walk | trench, sorted(frozen ^ (walk | trench))
    assert out["tick_freeze"][3] == out["menu"][3] == (0, 70, 5)
    assert frozen == set(out["menu"][2])  # the 5-tick cooldown: no over-dig with the 4-tick checks either


async def test_centring_never_turns_even_when_the_centre_is_behind(rig):
    """Live 2026-10-09 (attempt 115245): a staircase faced east, west, east ... for minutes. The nudge turned to face
    a cell centre behind the player and back again. It now presses back / strafe keys relative to the facing."""
    from rsg.motor.primitives.move import center

    w = flat_world(seed=3)
    w.player.x, w.player.z = 0.85, 0.75  # same cell (0, 0), off-centre behind and to the side when facing west
    w.player.yaw, w.player.pitch = 90.0, 30.0  # facing west (-x): the centre (0.5, 0.5) is behind-right
    r = await rig(w, think_pause="tick_freeze")
    mc = r.mc
    async with mc.frozen_reads():
        res = await center(mc)
    assert res.ok, res
    assert abs(((r.player.yaw - 90.0) + 180.0) % 360.0 - 180.0) < 1.0, r.player.yaw  # never turned
    assert abs(r.player.x - 0.5) <= 0.3 and abs(r.player.z - 0.5) <= 0.3
