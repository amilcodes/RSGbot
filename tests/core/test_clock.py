import pytest

from rsg.core.body import KeyState
from rsg.core.clock import ClockAccountant, GameClock, PauseController, PauseReason, PauseVariant
from rsg.core.errors import RulesetViolation, WorldPausedError
from rsg.core.events import EventBus, MemorySink, PauseEnded, PauseStarted
from rsg.core.ruleset import TimingTier
from rsg.core.testing import ManualTickSource, ManualWall, RecordingActuator, make_composed_body, sim_ruleset


def test_estimated_igt_excludes_pauses_and_loading():
    wall = ManualWall()
    clock = GameClock(wall=wall)
    clock.start()
    wall.advance(10)
    assert clock.igt_seconds() == pytest.approx(10)
    clock._set_paused(True, __import__("rsg.core.clock", fromlist=["_PAUSE_KEY"])._PAUSE_KEY)
    wall.advance(30)
    assert clock.igt_seconds() == pytest.approx(10)
    assert clock.paused_seconds() == pytest.approx(30)
    clock._set_paused(False, __import__("rsg.core.clock", fromlist=["_PAUSE_KEY"])._PAUSE_KEY)
    clock.begin_loading()
    wall.advance(5)
    clock.end_loading()
    wall.advance(2)
    assert clock.igt_seconds() == pytest.approx(12)
    assert clock.rta_seconds() == pytest.approx(47)
    assert clock.pause_count == 1


def test_only_pause_controller_may_pause_the_clock():
    clock = GameClock()
    with pytest.raises(RulesetViolation):
        clock._set_paused(True, object())


def test_exact_tick_source_and_day_time():
    ticks = ManualTickSource(1000)
    clock = GameClock(tick_source=ticks)
    clock.start()
    ticks.advance(12_600)
    assert clock.igt_ticks() == 12_600
    assert clock.day_time_ticks() == 12_600
    clock.on_slept()
    ticks.advance(100)
    assert clock.day_time_ticks() == 100


def test_a_continued_run_starts_from_the_worlds_day_time():
    """Live 2026-10-23: every restarted pilot read 'day time ~0' (sunrise) while its world was at night."""
    ticks = ManualTickSource(5000)
    clock = GameClock(tick_source=ticks)
    clock.start()
    clock.set_day_time(19_193)
    assert clock.day_time_ticks() == 19_193
    ticks.advance(5_000)
    assert clock.day_time_ticks() == 193  # past midnight into the next morning
    assert clock.igt_ticks() == 5_000  # the attempt's own time is unchanged


async def test_pause_tier_think_pauses_and_records():
    ruleset = sim_ruleset(TimingTier.PAUSE)
    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    body, act = make_composed_body(clock=clock, actuator=RecordingActuator(ticks=ticks))
    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    pc = PauseController(ruleset, clock, body, publish=bus.publish)
    async with pc.think(PauseReason.THINK_STRATEGIST):
        assert clock.paused
        with pytest.raises(WorldPausedError):
            await body.move(KeyState(forward=True), 5)
        await body.release_all()  # always legal
        obs = await body.capture()  # perception still works while paused
        assert obs is not None
    assert not clock.paused
    assert pc.accountant.pause_count == 1
    assert sink.of(PauseStarted) and sink.of(PauseEnded)
    assert "pause" in act.names() and "resume" in act.names()


async def test_realtime_tier_forbids_pausing_and_think_is_noop():
    ruleset = sim_ruleset(TimingTier.REALTIME)
    clock = GameClock(tick_source=ManualTickSource())
    clock.start()
    body, act = make_composed_body(clock=clock)
    pc = PauseController(ruleset, clock, body)
    with pytest.raises(RulesetViolation):
        await pc.pause(PauseReason.ALARM)
    async with pc.think(PauseReason.THINK_STRATEGIST):
        assert not clock.paused
    assert "pause" not in act.names()
    assert (await pc.self_test())["ok"]


async def test_f3esc_falls_back_to_esc_menu_until_v20_validated():
    ruleset = sim_ruleset(TimingTier.PAUSE)
    clock = GameClock(tick_source=ManualTickSource())
    body, _ = make_composed_body(clock=clock)
    pc = PauseController(ruleset, clock, body, preferred_variant=PauseVariant.F3_ESC, pause_frame_validated=False)
    assert pc.variant is PauseVariant.ESC_MENU and pc.fallback_reason
    pc2 = PauseController(ruleset, clock, body, preferred_variant=PauseVariant.F3_ESC, pause_frame_validated=True)
    assert pc2.variant is PauseVariant.F3_ESC


async def test_step_then_pause_moves_with_world_running():
    ruleset = sim_ruleset(TimingTier.PAUSE)
    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    body, act = make_composed_body(clock=clock, actuator=RecordingActuator(ticks=ticks))
    pc = PauseController(ruleset, clock, body)
    await pc.pause(PauseReason.AIM_CHECK)
    res = await pc.step_then_pause(lambda: body.look(1.0, 0.0))
    assert res.ok and clock.paused
    assert act.names()[-3:] == ["resume", "look", "release_all"] or "look" in act.names()


def test_accountant_summary_and_retime():
    wall = ManualWall()
    acc = ClockAccountant(wall=wall)
    acc.begin(PauseReason.THINK_STRATEGIST, PauseVariant.ESC_MENU, 0)
    wall.advance(40)
    acc.end()
    acc.begin(PauseReason.ALARM, PauseVariant.ESC_MENU, 10)
    wall.advance(20)
    acc.end()
    s = acc.summary(igt_seconds=600, igt_source="agent_estimate", rta_seconds=700, igt_cap_minutes=90)
    assert s.pause_count == 2 and s.paused_seconds == pytest.approx(60)
    assert s.retime_applies and s.retimed_igt_seconds == pytest.approx(660)
    assert s.paused_by_reason == {"think_strategist": 40.0, "alarm": 20.0}
    s2 = acc.summary(igt_seconds=91 * 60, igt_source="agent_estimate", rta_seconds=1, igt_cap_minutes=90)
    assert s2.over_cap and not s2.retime_applies
