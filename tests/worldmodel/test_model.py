"""WorldModel API: provider protocol, phase setting by the supervisor only, refresh, robustness."""

import asyncio

import pytest

from rsg.core.clock import GameClock
from rsg.core.errors import ContractViolation, LedgerWriteForbidden
from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordKind, MilestoneLedger, WriterKey
from rsg.core.observation import ScreenState, ScreenType
from rsg.core.skill import WorldViewProvider
from rsg.core.testing import ManualTickSource, sim_ruleset
from rsg.core.provenance import Provenance
from rsg.core.units import Dimension, Vec3
from rsg.core.events import RulesetViolationAttempt
from rsg.core.ruleset import RunMode
from rsg.worldmodel import PhaseSet, WorldModel, WorldModelConfig
from rsg.worldmodel.testing import f3, make_rig, obs


def test_implements_the_world_view_provider_protocol():
    rig = make_rig()
    wm: WorldViewProvider = rig.wm
    assert wm.latest().seq == 0
    v1 = rig.feed(1, f3=f3((0.0, 64.0, 0.0)))
    v2 = rig.feed(2, f3=f3((0.1, 64.0, 0.0)))
    assert (v1.seq, v2.seq) == (1, 2) and wm.latest() is v2


async def test_next_view_waits_for_a_newer_view_and_times_out():
    rig = make_rig()
    rig.feed(1)

    async def produce():
        await asyncio.sleep(0.01)
        rig.feed(2)

    task = asyncio.create_task(produce())
    v = await rig.wm.next_view(1, timeout_s=2.0)
    await task
    assert v.seq == 2
    v = await rig.wm.next_view(2, timeout_s=0.01)
    assert v.seq == 2  # timeout returns the latest
    assert (await rig.wm.next_view(0)).seq == 2  # already newer: immediate


def test_set_phase_only_with_the_supervisor_key():
    rig = make_rig()
    with pytest.raises(LedgerWriteForbidden):
        rig.wm.set_phase("portal", 1, key=WriterKey("supervisor"))  # a different key object
    with pytest.raises(LedgerWriteForbidden):
        rig.wm.set_phase("portal", 1, key=None)
    v = rig.wm.set_phase("portal", 1, key=rig.supervisor_key)
    assert v.phase == "portal" and v.stage_epoch == 1
    ev = rig.events(PhaseSet)
    assert len(ev) == 1 and ev[0].phase == "portal" and ev[0].stage_epoch == 1
    assert rig.feed(5).phase == "portal"
    with pytest.raises(ContractViolation):
        rig.wm.set_phase("overworld_kit", 0, key=rig.supervisor_key)


def test_without_a_bound_supervisor_nobody_sets_the_phase():
    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    wm = WorldModel(sim_ruleset(), clock, EventBus(), FactBase.load_core())
    with pytest.raises(LedgerWriteForbidden):
        wm.set_phase("portal", 1, key=WriterKey("supervisor"))
    key = WriterKey("supervisor")
    wm.bind_supervisor(MilestoneLedger(key, wm.mode), key)
    with pytest.raises(ContractViolation):
        wm.bind_supervisor(MilestoneLedger(key, wm.mode), key)
    with pytest.raises(ContractViolation):
        WorldModel(sim_ruleset(), clock, EventBus(), FactBase.load_core(), supervisor_key=key)


def test_ledgers_reject_writes_without_the_world_model_key():
    rig = make_rig()
    with pytest.raises(LedgerWriteForbidden):
        rig.wm.inventory.commit_full({}, [], key=WriterKey("rsg.worldmodel.WorldModel"), stamp=rig.clock.stamp())
    eid = rig.wm.coords.propose(CoordKind.WAYPOINT, Dimension.OVERWORLD, Vec3(0, 64, 0), confidence=1.0,
                                provenance=Provenance.SIM, stamp=rig.clock.stamp(), proposer="skill")
    with pytest.raises(LedgerWriteForbidden):
        rig.wm.coords.accept(eid, key=object())


def test_refresh_reissues_with_new_milestones():
    rig = make_rig()
    rig.feed(1, f3=f3((0.0, 64.0, 0.0)))
    from rsg.core.evidence import Evidence, EvidenceKind

    ev = Evidence(kind=EvidenceKind.READING, provenance=Provenance.SIM, stamp=rig.clock.stamp(), source="t", summary="lit")
    rig.milestones.record("portal.lit", "portal", [ev], key=rig.supervisor_key, stamp=rig.clock.stamp())
    v = rig.wm.refresh()
    assert v.seq == 2 and v.milestones.reached("portal.lit")
    assert v.position.value == Vec3(0.0, 64.0, 0.0)


def test_non_strict_mode_degrades_a_failing_step(monkeypatch):
    rig = make_rig(strict=False)

    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(rig.wm._keeper, "review_proposals", boom)
    v = rig.feed(1, f3=f3((0.0, 64.0, 0.0)))
    assert v.position.value is not None
    assert rig.wm.diagnostics()["stats"]["step_error.proposals"] == 1
    strict = make_rig(strict=True)
    monkeypatch.setattr(strict.wm._keeper, "review_proposals", boom)
    with pytest.raises(RuntimeError):
        strict.feed(1)


def test_loading_screens_can_drive_the_clock():
    rig = make_rig(config=WorldModelConfig(strict=True, drive_loading_clock=True))
    rig.feed(1, screen=ScreenState(screen=ScreenType.LOADING))
    assert rig.clock.loading
    rig.feed(2, screen=ScreenState(screen=ScreenType.IN_GAME))
    assert not rig.clock.loading
    plain = make_rig()
    plain.feed(1, screen=ScreenState(screen=ScreenType.LOADING))
    assert not plain.clock.loading


def test_update_latency_is_small():
    import time

    rig = make_rig()
    for t in range(20):
        rig.feed(t, f3=f3((t * 0.1, 64.0, 0.0)))
    t0 = time.perf_counter()
    n = 200
    for t in range(20, 20 + n):
        rig.wm.update(obs(t, f3=f3((t * 0.1, 64.0, 0.0))))
    per_tick_ms = (time.perf_counter() - t0) * 1000 / n
    assert per_tick_ms < 15.0  # generous bound; one perception tick budget


def _bare_wm(mode=None, strict=False):
    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    rig = make_rig(mode=mode) if mode is not None else None
    rs = rig.ruleset if rig is not None else sim_ruleset()
    bus = EventBus()
    from rsg.core.events import MemorySink

    sink = MemorySink()
    bus.add_sink(sink)
    return WorldModel(rs, clock, bus, FactBase.load_core(), config=WorldModelConfig(strict=strict)), sink


def test_binding_checks_the_ledger_writer_and_closes_at_the_first_update():
    wm, _ = _bare_wm()
    key = WriterKey("supervisor")
    with pytest.raises(ContractViolation):
        wm.bind_supervisor(MilestoneLedger(WriterKey("supervisor"), wm.mode), key)  # not this ledger's writer
    with pytest.raises(ContractViolation):
        wm.bind_supervisor(MilestoneLedger(key, wm.mode), object())  # type: ignore[arg-type]
    wm.update(obs(1))
    with pytest.raises(ContractViolation):
        wm.bind_supervisor(MilestoneLedger(key, wm.mode), key)  # too late: phase authority is fixed
    with pytest.raises(LedgerWriteForbidden):
        wm.set_phase("portal", 1, key=key)


def test_ruleset_mode_without_a_supervisor_raises_the_alarm():
    wm, sink = _bare_wm(mode=RunMode.RULESET_PAUSE)
    wm.update(obs(1, provenance=Provenance.PIXEL_HUD))
    wm.update(obs(2, provenance=Provenance.PIXEL_HUD))
    alarms = [e for e in sink.of(RulesetViolationAttempt) if "supervisor" in e.detail]
    assert len(alarms) == 1 and wm.diagnostics()["supervisor_bound"] is False
    strict, _ = _bare_wm(mode=RunMode.RULESET_PAUSE, strict=True)
    with pytest.raises(ContractViolation):
        strict.update(obs(1, provenance=Provenance.PIXEL_HUD))
    bound = make_rig(mode=RunMode.RULESET_PAUSE)
    bound.feed(1, provenance=Provenance.PIXEL_HUD)
    assert bound.events(RulesetViolationAttempt) == []


def test_continuous_xyz_keeps_the_held_dimension_current():
    """Live S1 2026-10-06: over snow the F3 dimension line was missed for minutes while XYZ read
    every frame; the held dimension went stale and every Overworld skill lost its precondition."""
    from rsg.core.observation import ReadingStatus

    rig = make_rig()
    rig.feed(1, f3=f3((0.5, 64.0, 0.5)))
    v = None
    for t in range(20, 4000, 20):
        v = rig.feed(t, f3=f3((0.5 + t / 400.0, 64.0, 0.5), dim=None))
    assert v is not None and v.dimension.value is Dimension.OVERWORLD
    assert v.dimension.status is not ReadingStatus.STALE and v.dimension.status is not ReadingStatus.UNKNOWN
    # without position fixes the held dimension still ages out
    rig2 = make_rig()
    rig2.feed(1, f3=f3((0.5, 64.0, 0.5)))
    v2 = rig2.feed(4000, f3=f3(None, dim=None))
    assert v2.dimension.status in (ReadingStatus.STALE, ReadingStatus.UNKNOWN)
