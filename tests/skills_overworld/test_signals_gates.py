"""The signals this module produces, read by the real gates (rsg.gates).

* ``portal.frame_cell`` (FrameCellTracker) opens ``gate.portal.water_before_lava`` for
  ``portal.cast`` only while water is verified in or beside the next target cell;
* ``survival.pillar`` (PillarTracker) opens ``gate.golem.pillar_first`` for
  ``overworld.kill_golem`` only on top of a pillar of the gated height built before the fight.
"""

import pytest

from rsg.core.events import EventBus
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
