"""Live S1 attempt 1 (2026-10-06): an unowned F3+Esc pause froze the world for minutes; the IGT
budget never expires on a frozen world, so the director ends such an attempt as ``stuck``."""

from types import SimpleNamespace

from rsg.live.director import DirectorOptions, SegmentDirector, _Watch
from rsg.live.spec import get_segment


def _director(tmp_path, limit=30.0):
    d = SegmentDirector.__new__(SegmentDirector)
    d.options = DirectorOptions(out_root=tmp_path, frozen_limit_s=limit)
    d.w = _Watch()
    d.spec = get_segment("S1_wood_to_stone")
    return d


def _sample(igt, paused=True):
    return SimpleNamespace(error=None, igt_ticks=igt, paused=paused)


def test_a_frozen_world_ends_the_attempt(tmp_path):
    d = _director(tmp_path)
    agent = SimpleNamespace(pause=SimpleNamespace(paused=False))
    assert d._frozen(agent, _sample(100), 0.0) is None
    assert d._frozen(agent, _sample(100), 10.0) is None
    assert d._frozen(agent, _sample(100), 41.0) is not None


def test_a_thinking_pause_or_a_ticking_world_is_not_stuck(tmp_path):
    d = _director(tmp_path)
    thinking = SimpleNamespace(pause=SimpleNamespace(paused=True))
    for t in range(0, 200, 10):
        assert d._frozen(thinking, _sample(100), float(t)) is None
    running = SimpleNamespace(pause=SimpleNamespace(paused=False))
    for t in range(0, 200, 10):
        assert d._frozen(running, _sample(100 + t * 15, paused=False), float(t)) is None


def test_a_creeping_world_ends_the_attempt(tmp_path):
    d = _director(tmp_path)
    d.options.slow_window_s = 100.0
    agent = SimpleNamespace(pause=SimpleNamespace(paused=False))
    out = None
    for t in range(0, 130, 1):
        igt = 100 + t * 2  # 0.1 s of IGT per wall second, the controller flapping
        agent.pause.paused = bool(t % 2)
        out = d._frozen(agent, _sample(igt, paused=bool(t % 2)), float(t)) or out
    assert out is not None and "nearly frozen" in out
    d2 = _director(tmp_path)
    d2.options.slow_window_s = 100.0
    for t in range(0, 130, 1):
        assert d2._frozen(agent, _sample(100 + t * 15, paused=False), float(t)) is None  # 0.75 IGT/wall: normal


class _Acc:
    def __init__(self):
        self.total = 0.0

    def paused_seconds(self):
        return self.total


def test_strategist_think_pauses_are_not_a_pause_resume_loop(tmp_path):
    """Live S1 attempt 20261006-123000-llm ended 'stuck' ("IGT advanced 29.6s in 150s wall") while six
    Opus thinks of 15-24 s held the world paused through the agent's PauseController: the world ran at
    a normal rate whenever the agent let it. Owned pause time is excluded from the rate."""
    d = _director(tmp_path)
    acc = _Acc()
    agent = SimpleNamespace(pause=SimpleNamespace(paused=False, accountant=acc))
    igt = 1000
    out = None
    # 300 s: every 25 s, 21 s of think pause (owned) then 4 s running at full rate (0.16 IGT per wall second overall)
    for t in range(0, 300):
        thinking = (t % 25) < 21
        agent.pause.paused = thinking
        if thinking:
            acc.total += 1.0
        else:
            igt += 20
        out = d._frozen(agent, _sample(igt, paused=thinking), float(t)) or out
    assert out is None
    # the same window with the pauses NOT owned (a pause/resume loop behind the controller's back) is stuck
    d2 = _director(tmp_path)
    acc2 = _Acc()
    agent2 = SimpleNamespace(pause=SimpleNamespace(paused=False, accountant=acc2))
    igt = 1000
    out = None
    for t in range(0, 300):
        if (t % 25) >= 21:
            igt += 20
        out = d2._frozen(agent2, _sample(igt, paused=False), float(t)) or out
    assert out is not None and "nearly frozen" in out


def test_mostly_owned_window_with_little_running_time_is_not_judged(tmp_path):
    d = _director(tmp_path)
    acc = _Acc()
    agent = SimpleNamespace(pause=SimpleNamespace(paused=True, accountant=acc))
    for t in range(0, 300):
        acc.total += 1.0 if t % 30 else 0.0  # 1 s of running per 30 s, nothing ticks (a slow resume)
        assert d._frozen(agent, _sample(1000), float(t)) is None
