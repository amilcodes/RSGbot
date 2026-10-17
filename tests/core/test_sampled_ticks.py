"""SampledTickSource and GameClock.attach_tick_source: the live clock from the director's oracle samples."""

from rsg.core.clock import GameClock, SampledTickSource


def test_the_clock_continues_from_its_estimate_and_then_counts_server_ticks():
    now = {"t": 0.0}
    wall = lambda: now["t"]  # noqa: E731
    clock = GameClock(wall=wall)
    clock.start()
    now["t"] = 10.0  # the estimate: 200 ticks
    src = SampledTickSource(wall=wall)
    src.update(5000)
    assert clock.attach_tick_source(src) and clock.igt_ticks() == 200
    src.update(5030)  # 30 server ticks while 10 wall seconds passed (a lagging, pausing server)
    now["t"] = 20.0
    assert clock.igt_ticks() == 230 + 20  # plus at most 1 s of running time since the sample
    src.update(5040)
    assert clock.igt_ticks() == 250  # never backwards
    now["t"] = 20.5
    assert clock.igt_ticks() == 250


def test_paused_time_adds_nothing_and_a_second_source_is_refused():
    now = {"t": 0.0}
    paused = {"p": True}
    src = SampledTickSource(running=lambda: not paused["p"], wall=lambda: now["t"])
    src.update(100)
    now["t"] = 5.0
    assert src.current_tick() == 100
    clock = GameClock(wall=lambda: now["t"])
    clock.start()
    assert clock.attach_tick_source(src) and not clock.attach_tick_source(SampledTickSource())
