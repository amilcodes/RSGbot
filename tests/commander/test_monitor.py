"""Tick-rate monitors: guard predicates, suspect re-reads ([R8]), salience glances ([R6]), pause health ([R3])."""

import pytest

from rsg.commander.compile import StepCompiler
from rsg.commander.config import CheckinConfig
from rsg.commander.dsl import Step, parse_args, parse_guard
from rsg.commander.memory import CommanderMemory
from rsg.commander.monitor import CommanderMonitor, PauseHealth, guard_spec
from rsg.core.observation import HudState, Reading
from rsg.core.predicates import default_registry
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.gates.testing import inventory
from rsg.supervisor.testing import sup_view


@pytest.fixture(scope="module")
def registry():
    from rsg.commander.macros import install_commander_skills
    from rsg.runner.registry import build_skill_registry

    reg = build_skill_registry()
    install_commander_skills(reg)
    return reg


def v(tick, x=0.0, *, seq=None, conf=1.0, logs=0, hud=None):
    pos = Reading.ok(Vec3(x, 64.0, 0.0), provenance=Provenance.SIM, stamp=Stamp(tick=tick, wall=tick / 20), source="t", confidence=conf)
    kw = dict(phase="overworld_kit", position=pos, dimension=Dimension.OVERWORLD, inventory_snapshot=inventory({"minecraft:oak_log": logs}))
    if hud is not None:
        kw["hud"] = hud
    return sup_view(tick, seq=seq or tick, **kw)


def setup(registry, op="goto", args="target=xyz:100/64/0", guards=("no_progress(6s,2b)",)):
    reg = default_registry()
    glances = []
    mon = CommanderMonitor(CheckinConfig(progress_check_s=2.0, expected_speed_bps=1.5), on_glance=lambda sw, reasons, view: glances.append(reasons))
    mon.register(reg)
    comp = StepCompiler(registry, CommanderMemory(), predicates=reg)
    plan, errs = comp.compile_step(Step(op=op, args=parse_args(op, args), budget_s=60, guards=tuple(parse_guard(g) for g in guards)), v(0))
    assert not errs
    return reg, mon, plan, glances


def test_no_progress_position_trips_after_the_window(registry):
    reg, mon, plan, _ = setup(registry)
    mon.begin_step(plan, v(0))
    specs = mon.specs_for(plan)
    assert specs[0].name == "commander.interrupt"
    np_spec = next(s for s in specs if s.name == "commander.no_progress")
    for t in range(0, 200, 10):  # moving 1 block / 10 ticks: on track
        reg.evaluate(specs[0], v(t, x=t / 10))
        assert not reg.evaluate(np_spec, v(t, x=t / 10)).effective
    for t in range(200, 400, 10):  # stuck
        reg.evaluate(specs[0], v(t, x=20.0))
    assert reg.evaluate(np_spec, v(400, x=20.0)).effective


def test_suspect_reading_needs_a_second_read(registry):
    reg, mon, plan, _ = setup(registry)
    mon.begin_step(plan, v(0))
    np_spec = next(s for s in mon.specs_for(plan) if s.name == "commander.no_progress")
    for t in range(0, 300, 10):
        reg.evaluate(mon.specs_for(plan)[0], v(t, x=0.0))
    assert not reg.evaluate(np_spec, v(300, x=0.0, conf=0.5)).effective  # suspect: re-read first
    assert not reg.evaluate(np_spec, v(300, x=0.0, conf=0.5)).effective  # the same view again is not a re-read
    assert reg.evaluate(np_spec, v(310, x=0.0, conf=0.5)).effective
    assert mon.steps[plan.uid].trips[-1]["suspect"] is True


def test_count_progress_on_stationary_ops(registry):
    reg, mon, plan, _ = setup(registry, op="gather", args="item=#logs count=8", guards=())
    mon.begin_step(plan, v(0))
    np_spec = next(s for s in mon.specs_for(plan) if s.name == "commander.no_progress")
    assert np_spec.args["mode"] == "count"
    for t in range(0, 500, 20):
        reg.evaluate(mon.specs_for(plan)[0], v(t, logs=t // 100))
    assert not reg.evaluate(np_spec, v(500, logs=5)).effective  # standing still while chopping is fine
    for t in range(520, 1000, 20):
        reg.evaluate(mon.specs_for(plan)[0], v(t, logs=5))
    assert reg.evaluate(np_spec, v(1000, logs=5)).effective


def test_interrupt_and_done_guard(registry):
    reg, mon, plan, _ = setup(registry, op="wait", args="seconds=10", guards=("item_at_least(#logs,3):done",))
    mon.begin_step(plan, v(0))
    specs = mon.specs_for(plan)
    assert not reg.evaluate(specs[0], v(5)).effective
    mon.interrupt(plan.uid, "glance_abort:wrong target")
    assert reg.evaluate(specs[0], v(6)).effective
    done = next(s for s in specs if s.name == "commander.item_at_least")
    assert reg.evaluate(done, v(7, logs=3)).effective and not reg.evaluate(done, v(8, logs=1)).effective


def test_dry_land_low_air_needs_confirmation(registry):
    reg, mon, plan, _ = setup(registry, op="wait", args="seconds=10", guards=("air_below(4)",))
    mon.begin_step(plan, v(0))
    s = guard_spec(parse_guard("air_below(4)"), plan)
    dry = HudState(health=20.0, air=1, underwater=False)
    assert not reg.evaluate(s, v(10, hud=dry)).effective
    assert reg.evaluate(s, v(11, hud=dry)).effective
    wet = HudState(health=20.0, air=1, underwater=True)
    mon.begin_step(plan, v(20))
    assert reg.evaluate(s, v(21, hud=wet)).effective


def test_slow_progress_salience_asks_for_a_glance(registry):
    reg, mon, plan, glances = setup(registry)
    mon.begin_step(plan, v(0))
    ip = mon.specs_for(plan)[0]
    for t in range(0, 200, 5):
        reg.evaluate(ip, v(t, x=t / 400))  # 0.05 b/s against an expected 1.5
    assert glances and any("slow progress" in r for r in glances[0])
    sw = mon.steps[plan.uid]
    assert sw.glance_inflight and sw.glances == 1


async def test_pause_health_counts_and_forces_leaks():
    class Clock:
        paused = True

    class Pause:
        resumed = 0

        async def resume(self):
            self.resumed += 1
            Clock.paused = False

    ph = PauseHealth(max_leaks=2)
    p = Pause()
    assert await ph.after_think(p, Clock, where="plan") is True and p.resumed == 1 and ph.leaks == 1
    Clock.paused = True
    assert await ph.after_think(p, Clock, where="plan") is False and ph.leaks == 2
    assert await ph.after_think(p, Clock, where="plan") is True  # running: no leak


def test_count_progress_accepts_other_items_collected(registry):
    """A count step that collects other items (a staircase digging dirt before the first stone)
    is progressing; nothing collected and no movement still trips (live S1 2026-10-07 N4)."""
    from rsg.gates.testing import inventory as inv

    reg, mon, plan, _ = setup(registry, op="mine_down", args="target_y_min=55 target_y_max=62", guards=())
    mon.begin_step(plan, v(0))
    specs = mon.specs_for(plan)
    np_spec = next(s for s in specs if s.name == "commander.no_progress")
    assert np_spec.args["mode"] == "count"

    def dv(tick, dirt):
        pos = Reading.ok(Vec3(0.0, 64.0, 0.0), provenance=Provenance.SIM, stamp=Stamp(tick=tick, wall=tick / 20), source="t", confidence=1.0)
        return sup_view(tick, seq=tick, phase="overworld_kit", position=pos, dimension=Dimension.OVERWORLD, inventory_snapshot=inv({"minecraft:dirt": dirt}))

    for t in range(0, 500, 20):
        reg.evaluate(specs[0], dv(t, t // 100))
    assert not reg.evaluate(np_spec, dv(500, 5)).effective  # dirt collected: progressing
    for t in range(520, 1100, 20):
        reg.evaluate(specs[0], dv(t, 5))
    assert reg.evaluate(np_spec, dv(1100, 5)).effective  # nothing collected, not moving: stalled


def test_count_guard_holds_off_while_a_block_is_targeted(registry):
    """N4 (live, 2026-10-07): the first gather stood at a birch trunk with the crosshair on it and was cut
    by no_progress(20s,1b) about 1 s before its first log. A targeted block earns one grace of half the
    window; the log then counts, and a crosshair parked on a block with nothing coming still trips."""
    from rsg.core.observation import F3Readout
    from rsg.core.units import BlockPos

    reg, mon, plan, _ = setup(registry, op="gather", args="item=#logs count=8", guards=())
    mon.begin_step(plan, v(0))
    specs = mon.specs_for(plan)
    np_spec = next(s for s in specs if s.name == "commander.no_progress")
    trunk = F3Readout(targeted_block=BlockPos(0, 65, 1), targeted_block_id="minecraft:birch_log")

    def tv(tick, logs=0):
        return v(tick, logs=logs).evolve(f3=Reading.ok(trunk, provenance=Provenance.SIM, stamp=Stamp(tick=tick, wall=tick / 20), source="t"))

    for t in range(0, 400, 20):
        reg.evaluate(specs[0], tv(t))
    assert not reg.evaluate(np_spec, tv(400)).effective  # 20 s, nothing yet, but chopping the trunk
    assert not reg.evaluate(np_spec, tv(420)).effective
    assert not reg.evaluate(np_spec, tv(440, logs=1)).effective  # the log arrives
    tripped_at = None
    for t in range(460, 1400, 20):
        reg.evaluate(specs[0], tv(t, logs=1))
        if reg.evaluate(np_spec, tv(t, logs=1)).effective:
            tripped_at = t
            break
    # nothing more: the window (20 s after the log) plus one grace of 10 s, then it trips
    assert tripped_at is not None and 440 + 400 + 200 - 40 <= tripped_at <= 440 + 400 + 200 + 40, tripped_at


def test_count_guard_without_a_target_still_trips_at_the_window(registry):
    reg, mon, plan, _ = setup(registry, op="gather", args="item=#logs count=8", guards=())
    mon.begin_step(plan, v(0))
    specs = mon.specs_for(plan)
    np_spec = next(s for s in specs if s.name == "commander.no_progress")
    for t in range(0, 400, 20):
        reg.evaluate(specs[0], v(t))
    assert reg.evaluate(np_spec, v(400)).effective


def _cv(tick, *, y=64.0, x=0.0, yaw=0.0, target=None, cobble=0):
    """A count-step view: position, facing and the F3 targeted block (``target``: (BlockPos, id) or None)."""
    from rsg.core.observation import F3Readout
    from rsg.core.units import Facing

    st = Stamp(tick=tick, wall=tick / 20)
    pos = Reading.ok(Vec3(x, y, 0.0), provenance=Provenance.SIM, stamp=st, source="t")
    f3 = F3Readout() if target is None else F3Readout(targeted_block=target[0], targeted_block_id=target[1])
    kw = dict(phase="overworld_kit", position=pos, dimension=Dimension.OVERWORLD, facing=Facing(yaw, 40.0), inventory_snapshot=inventory({"minecraft:cobblestone": cobble}))
    return sup_view(tick, seq=tick, **kw).evolve(f3=Reading.ok(f3, provenance=Provenance.SIM, stamp=st, source="t"))


def _count_step(registry, item="cobblestone"):
    reg, mon, plan, _ = setup(registry, op="gather", args=f"item={item} count=3", guards=())
    specs = mon.specs_for(plan)
    return reg, mon, plan, specs, next(s for s in specs if s.name == "commander.no_progress")



def _first_trip(reg, mon, specs, np_spec, views):
    """Observe and evaluate each view in turn; the tick of the first effective trip (None: never)."""
    for view in views:
        mon.observe(view)
        reg.evaluate(specs[0], view)
        if reg.evaluate(np_spec, view).effective:
            return view.stamp.tick
    return None


def test_count_guard_counts_a_staircase_descent(registry):
    """A staircase step is 1 down and 1 forward (1.41 b, under the 1.5 b travel rule); through dirt and
    stone with nothing yet counted, a step down every 15 s IGT is progress (progression replay, ACT #25)."""
    reg, mon, plan, specs, np_spec = _count_step(registry)
    mon.begin_step(plan, _cv(0))
    stairs = [_cv(t, y=64.0 - (t // 300), x=float(t // 300)) for t in range(0, 1220, 20)]  # 4 steps, 15 s apart
    assert _first_trip(reg, mon, specs, np_spec, stairs) is None
    level = [_cv(t, y=60.0, x=4.0) for t in range(1220, 2400, 20)]
    trip = _first_trip(reg, mon, specs, np_spec, level)
    assert trip is not None and trip <= 1200 + 400 + 40, trip  # level and nothing gained: the 20 s window


def test_count_guard_counts_a_block_broken_that_dropped_nothing(registry):
    """Snow broken by hand drops nothing; the crosshair falls through to the block behind while the player
    stands still and does not turn: a block was broken (live S1 2026-10-07, the v1 snowy peak)."""
    from rsg.core.units import BlockPos

    reg, mon, plan, specs, np_spec = _count_step(registry)
    mon.begin_step(plan, _cv(0))
    snow = [(BlockPos(0, 64, z), "minecraft:snow_block") for z in range(2, 12)]
    # one snow block broken every 12 s, each about 1 s after the 20 s window would have closed without it
    views = [_cv(t, target=snow[t // 240]) for t in range(0, 2400, 20)]
    assert _first_trip(reg, mon, specs, np_spec, views) is None
    assert mon.steps[plan.uid].last_break_s is not None
    stuck = [_cv(t, target=snow[9]) for t in range(2400, 3600, 20)]
    trip = _first_trip(reg, mon, specs, np_spec, stuck)
    assert trip is not None and trip <= 2280 + 400 + 200 + 40, trip  # nothing since the last break: trips


def test_a_turn_is_not_a_block_broken(registry):
    """Turning between two blocks changes the target too, but the facing moved: no break is counted."""
    from rsg.core.units import BlockPos

    reg, mon, plan, specs, np_spec = _count_step(registry)
    mon.begin_step(plan, _cv(0))
    a, b = (BlockPos(0, 64, 2), "minecraft:stone"), (BlockPos(2, 64, 0), "minecraft:stone")
    views = [_cv(t, yaw=(0.0 if (t // 20) % 2 == 0 else 90.0), target=(a if (t // 20) % 2 == 0 else b)) for t in range(0, 1400, 20)]
    trip = _first_trip(reg, mon, specs, np_spec, views)
    assert mon.steps[plan.uid].last_break_s is None
    assert trip is not None and trip <= 400 + 200 + 40, trip


def test_position_guard_counts_blocks_broken_while_tunnelling(registry):
    """A tunnel through stone moves under 2 b in 8 s but breaks a block every few seconds: that is progress
    (live FULL_to_nether 2026-10-09, attempt 014042: five tunnels cut by no_progress(8s,2b) while digging)."""
    from rsg.core.units import BlockPos

    reg, mon, plan, _ = setup(registry, op="tunnel", args="heading=90 n=20", guards=())
    specs = mon.specs_for(plan)
    np_spec = next(s for s in specs if s.name == "commander.no_progress")
    mon.begin_step(plan, _cv(0))
    stone = [(BlockPos(x, 64, 0), "minecraft:stone") for x in range(1, 40)]
    # every 3 s (60 ticks): stand and break the stone ahead (the crosshair falls to the next one), then step
    # 0.5 b: never 2 b in an 8 s window
    def tunnel_view(t: int):
        k, ph = divmod(t, 60)
        return _cv(t, x=0.5 * k + (0.25 if ph >= 40 else 0.0), target=stone[k + (1 if ph >= 20 else 0)])

    views = [tunnel_view(t) for t in range(0, 1600, 20)]
    assert _first_trip(reg, mon, specs, np_spec, views) is None
    stuck = [_cv(t, x=0.5 * 26 + 0.25, target=stone[27]) for t in range(1600, 2800, 20)]
    assert _first_trip(reg, mon, specs, np_spec, stuck) is not None  # nothing broken and no travel: trips
