"""Live micro-bench T1 (2026-10-06): the profile declared FOV 110 while the client rendered 70, so
every vision-spotter aim landed about twice as far off-centre as the target. The director
measures the client's FOV once per process (pixel probe) and refuses a mismatch."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from rsg.core.config import Settings
from rsg.live import director as dmod
from rsg.live.director import AttemptRefused, DirectorOptions, SegmentDirector


def _director(tmp_path, measured):
    """``measured``: one value for every probe, or a list (one per probe in order)."""
    d = SegmentDirector.__new__(SegmentDirector)
    d.options = DirectorOptions(out_root=tmp_path, verify_fov=True)
    d.settings = Settings()
    d.logged = []
    d._oplog = lambda what, detail="": d.logged.append((what, detail))
    calls = []

    async def measure(agent, turns=(0.0, 90.0, 180.0)):
        calls.append(1)
        return (measured[len(calls) - 1] if isinstance(measured, list) else measured), "test"

    d._measure_fov = measure
    agent = SimpleNamespace(body=SimpleNamespace(view=SimpleNamespace(fov_deg=110.0), observe=None, look=None))
    return d, agent, calls


async def test_a_client_fov_other_than_the_declared_one_refuses_the_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(dmod, "_FOV_MEASURED", {})
    d, agent, calls = _director(tmp_path, 70.0)
    with pytest.raises(AttemptRefused, match="RSG__CLIENT__FOV_NORMAL=70"):
        await d._verify_fov(agent)
    assert calls == [1, 1]  # a mismatch is confirmed from other directions before the attempt is refused


async def test_one_misread_view_does_not_refuse_the_attempt(tmp_path, monkeypatch):
    """Live 2026-10-24 RSGZ-9: one probe read 122.2 (thin margin, a river bank) where every earlier probe of the same
    client read 110; the attempt was refused. A second reading from other directions settles it."""
    monkeypatch.setattr(dmod, "_FOV_MEASURED", {})
    d, agent, calls = _director(tmp_path, [122.2, 110.0])
    await d._verify_fov(agent)
    assert calls == [1, 1] and any(w == "FOV probe again" for w, _ in d.logged)


async def test_a_matching_or_inconclusive_probe_lets_the_attempt_run(tmp_path, monkeypatch):
    monkeypatch.setattr(dmod, "_FOV_MEASURED", {})
    d, agent, _ = _director(tmp_path, 108.5)
    await d._verify_fov(agent)
    monkeypatch.setattr(dmod, "_FOV_MEASURED", {})
    d, agent, _ = _director(tmp_path, None)
    await d._verify_fov(agent)
    assert d.logged and d.logged[0][0] == "FOV probe inconclusive"


def test_the_screen_lock_probe_reads_the_io_registry():
    from types import SimpleNamespace as NS

    from rsg.live.macos import screen_locked

    locked = "<key>IOConsoleUsers</key><array/><key>CGSSessionScreenIsLocked</key>\n\t\t\t<true/>"
    assert screen_locked(run=lambda *a, **k: NS(stdout=locked)) is True
    assert screen_locked(run=lambda *a, **k: NS(stdout=locked.replace("<true/>", "<false/>"))) is False
    assert screen_locked(run=lambda *a, **k: NS(stdout="<key>IOConsoleUsers</key><array/>")) is False  # key absent: not locked
    assert screen_locked(run=lambda *a, **k: NS(stdout="")) is None


async def test_a_locked_screen_ends_the_attempt_as_game_unavailable(tmp_path, monkeypatch):
    import asyncio

    from rsg.live.director import _Watch
    from rsg.live.spec import get_segment

    d = SegmentDirector.__new__(SegmentDirector)
    d.options = DirectorOptions(out_root=tmp_path, sample_period_s=0.01)
    d.spec = get_segment("S1_wood_to_stone")
    d.w = _Watch()
    d.screen_lock_probe = lambda: True
    d._op = None
    sample = SimpleNamespace(error=None, igt_ticks=100, paused=False, alive=True, scenario=None, player=None, inventory={}, wall=0.0)

    async def samp(gate=None):
        return sample

    d.arena = SimpleNamespace(sample=samp)
    d._note_sample = lambda s: None
    d._note_view = lambda agent: None
    d._frozen = lambda agent, s, now: None
    d.igt_used_s = lambda: 1.0
    monkeypatch.setattr(dmod, "score_gate", lambda gate, s: SimpleNamespace(passed=False))
    task = asyncio.create_task(asyncio.sleep(10))
    try:
        out = await d._watch(SimpleNamespace(), task)
    finally:
        task.cancel()
    assert out[0] == "game_unavailable" and "locked" in out[1]


def test_a_locked_screen_does_not_matter_in_full_background_play():
    from rsg.live.director import _lock_matters_for

    assert _lock_matters_for("mod", "mod") is False  # mod input + mod frames keep working while the Mac is locked
    assert _lock_matters_for("mod", "window") is True
    assert _lock_matters_for("os", "mod") is True


async def test_a_nearly_full_disk_ends_the_attempt_with_its_record(tmp_path, monkeypatch):
    """Live 2026-10-20: swap grew to 23 GB mid-run and the disk fell to 527 MB free; the start-only guard never saw it."""
    import asyncio

    from rsg.live.director import _Watch
    from rsg.live.spec import get_segment

    d = SegmentDirector.__new__(SegmentDirector)
    d.options = DirectorOptions(out_root=tmp_path, sample_period_s=0.01)
    d.spec = get_segment("S1_wood_to_stone")
    d.w = _Watch()
    d.screen_lock_probe = None
    d._op = None
    sample = SimpleNamespace(error=None, igt_ticks=100, paused=False, alive=True, scenario=None, player=None, inventory={}, wall=0.0)

    async def samp(gate=None):
        return sample

    d.arena = SimpleNamespace(sample=samp)
    d._note_sample = lambda s: None
    d._note_view = lambda agent: None
    d._frozen = lambda agent, s, now: None
    d.igt_used_s = lambda: 1.0
    monkeypatch.setattr(dmod, "score_gate", lambda gate, s: SimpleNamespace(passed=False))
    monkeypatch.setattr(dmod, "disk_free_gb", lambda path=None: 0.5)
    task = asyncio.create_task(asyncio.sleep(10))
    try:
        out = await d._watch(SimpleNamespace(), task)
    finally:
        task.cancel()
    assert out[0] == "game_unavailable" and "disk is nearly full" in out[1]
    assert dmod.disk_free_gb.__name__ and isinstance(dmod.DISK_FLOOR_GB, float)
