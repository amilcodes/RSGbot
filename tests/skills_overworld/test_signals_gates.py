"""The signals this module produces, read by the real gates (rsg.gates).

* ``portal.frame_cell`` (FrameCellTracker) opens ``gate.portal.water_before_lava`` for
  ``portal.cast`` only while water is verified in or beside the next target cell;
* ``survival.pillar`` (PillarTracker) opens ``gate.golem.pillar_first`` for
  ``overworld.kill_golem`` only on top of a pillar of the gated height built before the fight.
"""

import pytest

from rsg.core.events import EventBus
from rsg.core.observation import Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view, ok
from rsg.core.units import Dimension, Vec3
from rsg.gates import GateRegistry
from rsg.gates.signals import EXTRA_FRAME_CELL, EXTRA_PILLAR, FrameCell, PillarStand
from rsg.skills.overworld import KILL_GOLEM, PillarTracker
from rsg.skills.overworld.events import PillarBuilt, PillarLeft
from rsg.skills.portal import CAST, FrameCellTracker
from rsg.skills.portal.events import CellCast, FrameCellChecked

OW = Dimension.OVERWORLD


def check(ready: bool = True, below: bool = False, tick: int = 100, dim: str = "minecraft:overworld") -> FrameCellChecked:
    return FrameCellChecked(skill="portal.cast", dimension=dim, target=(1, 63, 0), contact=(2, 63, 0), water_in_or_beside=ready, water_only_below=below, tick=tick)


def test_frame_cell_tracker_lifecycle():
    bus = EventBus(run_id="t")
    tr = FrameCellTracker(max_age_ticks=50)
    tr.attach(bus)
    assert tr.frame_cell(OW, 100) is None
    bus.publish(check())
    r = tr.frame_cell(OW, 120)
    assert r is not None and r.provenance is Provenance.LEDGER
    assert FrameCell.model_validate(r.value).water_in_or_beside
    assert tr.frame_cell(Dimension.NETHER, 120) is None
    assert tr.frame_cell(OW, 200) is None  # expired
    bus.publish(CellCast(skill="portal.cast", label="B1", target=(1, 63, 0), result="minecraft:obsidian", attempt=1))
    assert tr.frame_cell(OW, 120) is None  # the target was cast: the next one is unchecked


def _view_with(extras: dict, *, pos: Vec3 = Vec3(0.5, 64, 0.5)) -> object:
    """A view with no hazard or detection in it (known empty), so only the gate under test can bite."""
    return make_view(RunMode.OFFLINE_SIM, dimension=ok(OW), position=ok(pos), hazards=ok(()), detections=ok(()), extras=extras)


def golem_gate_open(gates: GateRegistry, view) -> bool:
    return "gate.golem.pillar_first" not in gates.allows(view, KILL_GOLEM.spec)[1]


def test_water_before_lava_gate_reads_the_tracker(full_facts):
    gates = GateRegistry(full_facts)
    allowed, blockers = gates.allows(_view_with({}), CAST.spec)
    assert not allowed and "gate.portal.water_before_lava" in blockers
    tr = FrameCellTracker()
    tr.on_event(check())
    view = _view_with({EXTRA_FRAME_CELL: tr.frame_cell(OW, 110, stamp=Stamp(tick=110))})
    allowed, blockers = gates.allows(view, CAST.spec)
    assert allowed, blockers
    tr.on_event(check(ready=False, below=True))
    view = _view_with({EXTRA_FRAME_CELL: tr.frame_cell(OW, 110, stamp=Stamp(tick=110))})
    assert not gates.allows(view, CAST.spec)[0]


def test_pillar_tracker_and_golem_gate(full_facts):
    gates = GateRegistry(full_facts)
    tr = PillarTracker()
    assert not golem_gate_open(gates, _view_with({}))
    tr.on_event(PillarBuilt(skill="overworld.golem_pillar", dimension=OW.value, top=(0, 74, 0), height_blocks=4, built_before_engagement=True))
    on_top = tr.pillar(Vec3(0.5, 74.0, 0.5), OW, now_tick=1)
    assert on_top is not None and PillarStand.model_validate(on_top.value).standing_on_top
    assert golem_gate_open(gates, _view_with({EXTRA_PILLAR: on_top}))
    assert gates.allows(_view_with({EXTRA_PILLAR: on_top}), KILL_GOLEM.spec)[0]
    off = tr.pillar(Vec3(3.5, 70.0, 0.5), OW, now_tick=1)
    assert off is not None and not off.value["standing_on_top"]
    assert not golem_gate_open(gates, _view_with({EXTRA_PILLAR: off}))
    tr.on_event(PillarLeft(skill="overworld.kill_golem", dimension=OW.value, top=(0, 74, 0)))
    assert tr.pillar(Vec3(0.5, 74.0, 0.5), OW) is None


@pytest.mark.parametrize("height,engaged,ok_", [(4, False, True), (3, False, False), (4, True, False)])
def test_golem_gate_needs_height_and_no_prior_fight(full_facts, height, engaged, ok_):
    gates = GateRegistry(full_facts)
    tr = PillarTracker()
    tr.on_event(PillarBuilt(skill="overworld.golem_pillar", dimension=OW.value, top=(0, 74, 0), height_blocks=height, built_before_engagement=not engaged))
    r = tr.pillar(Vec3(0.5, 74.0, 0.5), OW, now_tick=1)
    assert golem_gate_open(gates, _view_with({EXTRA_PILLAR: r})) is ok_


# --- the trackers read only observed positions and dimensions -------------------------------------------------------


def _reading(value, *, provenance=Provenance.SIM, status=ReadingStatus.OK, confidence=1.0, tick=5) -> Reading:
    return Reading(value=value, status=status, confidence=confidence, provenance=provenance, stamp=Stamp(tick=tick, wall=tick / 20.0), source="test")


def _built_tracker() -> PillarTracker:
    tr = PillarTracker()
    tr.on_event(PillarBuilt(skill="overworld.golem_pillar", dimension=OW.value, top=(0, 74, 0), height_blocks=4, built_before_engagement=True))
    return tr


def test_pillar_reading_from_an_observed_position_keeps_its_confidence_and_stamp():
    tr = _built_tracker()
    view = make_view(RunMode.OFFLINE_SIM, dimension=_reading(OW), position=_reading(Vec3(0.5, 74.0, 0.5), confidence=0.8, tick=7))
    r = tr.reading_for(view)
    assert r is not None and r.value["standing_on_top"]
    assert r.provenance is Provenance.CALCULATED and r.confidence <= 0.8 and r.stamp.tick == 7


@pytest.mark.parametrize(
    "position",
    [
        _reading(Vec3(0.5, 74.0, 0.5), provenance=Provenance.DEAD_RECKONED),
        _reading(Vec3(0.5, 74.0, 0.5), status=ReadingStatus.STALE),
        _reading(Vec3(0.5, 74.0, 0.5), status=ReadingStatus.LOW_CONFIDENCE, confidence=0.3),
        _reading(Vec3(0.5, 74.0, 0.5), provenance=Provenance.ASSUMED),
    ],
    ids=["dead_reckoned", "stale", "low_confidence", "assumed"],
)
def test_a_guessed_or_stale_position_never_opens_the_golem_gate(full_facts, position):
    tr = _built_tracker()
    view = make_view(RunMode.OFFLINE_SIM, dimension=_reading(OW), position=position, hazards=ok(()), detections=ok(()))
    assert tr.reading_for(view) is None
    assert not golem_gate_open(GateRegistry(full_facts), view)


@pytest.mark.parametrize(
    "dimension",
    [_reading(OW, provenance=Provenance.LEDGER), _reading(OW, status=ReadingStatus.STALE)],
    ids=["ledger", "stale"],
)
def test_frame_cell_reading_needs_an_observed_dimension(dimension):
    tr = FrameCellTracker()
    tr.on_event(check(tick=0))
    assert tr.reading_for(make_view(RunMode.OFFLINE_SIM, dimension=_reading(OW))) is not None
    assert tr.reading_for(make_view(RunMode.OFFLINE_SIM, dimension=dimension)) is None


# --- looted structures leave the candidates (until CoordinateBook.propose_update exists) -------------------------


def test_a_looted_record_retires_the_survey_record_of_the_same_structure():
    from rsg.core.ledger import CoordinateBook, CoordKind, WriterKey
    from rsg.skills.overworld.signals import nearest_record, structure_records
    from rsg.skills.overworld.testing import record_structure

    key = WriterKey("worldmodel")
    book = CoordinateBook(key, RunMode.OFFLINE_SIM)
    record_structure(book, key, CoordKind.VILLAGE, (40.0, 70.0, 40.0))  # the survey's record
    record_structure(book, key, CoordKind.VILLAGE, (200.0, 70.0, 0.0))  # another village, far away
    view = make_view(RunMode.OFFLINE_SIM, coords=book.snapshot())
    assert len(structure_records(view, "village")) == 2
    record_structure(book, key, CoordKind.VILLAGE, (43.0, 70.0, 38.0), attrs={"looted": True})  # the looter's re-proposal
    view = make_view(RunMode.OFFLINE_SIM, coords=book.snapshot())
    left = structure_records(view, "village")
    assert [e.pos.x for e in left] == [200.0]
    assert nearest_record(view, "village", Vec3(40.0, 70.0, 40.0)).pos.x == 200.0
    record_structure(book, key, CoordKind.VILLAGE, (198.0, 70.0, 1.0), attrs={"looted": True})
    assert nearest_record(make_view(RunMode.OFFLINE_SIM, coords=book.snapshot()), "village", Vec3(0, 70, 0)) is None
