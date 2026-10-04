import pytest

from rsg.core.errors import EvidenceRequired, LedgerWriteForbidden
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.ledger import (
    CoordinateBook,
    CoordKind,
    EntryStatus,
    InventoryLedger,
    LedgerDelta,
    MilestoneLedger,
    PendingStatus,
    WriterKey,
)
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3


def ev(prov=Provenance.PIXEL_GUI, wall=1.0):
    return Evidence(kind=EvidenceKind.INVENTORY_READ, provenance=prov, stamp=Stamp(tick=1, wall=wall), source="gui", summary="read")


def test_single_writer_inventory():
    key = WriterKey("worldmodel")
    led = InventoryLedger(key, RunMode.RULESET_PAUSE)
    pid = led.propose_delta(LedgerDelta(item="minecraft:ender_pearl", delta=6, reason="barter"), "skill", Stamp(wall=0.5))
    assert led.snapshot().count("minecraft:ender_pearl") is None  # unknown until verified
    with pytest.raises(LedgerWriteForbidden):
        led.commit_full({("minecraft:ender_pearl", None): 6}, [ev()], key=WriterKey("worldmodel"), stamp=Stamp(wall=1.0))
    led.commit_full({("minecraft:ender_pearl", None): 6}, [ev()], key=key, stamp=Stamp(wall=1.0))
    snap = led.snapshot()
    assert snap.known and snap.count("minecraft:ender_pearl") == 6
    assert next(p for p in snap.pending if p.pending_id == pid).status is PendingStatus.SUPERSEDED


def test_commit_requires_observational_evidence_in_mode():
    key = WriterKey("worldmodel")
    led = InventoryLedger(key, RunMode.RULESET_PAUSE)
    with pytest.raises(EvidenceRequired):
        led.commit_full({("minecraft:dirt", None): 3}, [ev(Provenance.ASSUMED)], key=key, stamp=Stamp())
    with pytest.raises(EvidenceRequired):
        led.commit_full({("minecraft:dirt", None): 3}, [ev(Provenance.STATE_LOS)], key=key, stamp=Stamp())
    with pytest.raises(EvidenceRequired):
        led.commit_partial({("minecraft:dirt", None): 3}, [ev()], key=key, stamp=Stamp())  # partial before full


def test_partial_commit_resolves_pending():
    key = WriterKey("worldmodel")
    led = InventoryLedger(key, RunMode.OFFLINE_SIM)
    led.commit_full({("minecraft:blaze_rod", None): 2}, [ev(Provenance.SIM)], key=key, stamp=Stamp(wall=1))
    pid = led.propose_delta(LedgerDelta(item="minecraft:blaze_rod", delta=1, reason="kill"), "skill", Stamp(wall=2))
    assert led.snapshot().count("minecraft:blaze_rod", include_pending=True) == 3
    led.commit_partial({("minecraft:blaze_rod", None): 3}, [ev(Provenance.SIM, 3)], key=key, stamp=Stamp(wall=3), resolves=[pid])
    snap = led.snapshot()
    assert snap.count("minecraft:blaze_rod") == 3
    assert snap.pending[0].status is PendingStatus.COMMITTED


def test_coordinate_book_proposals_need_acceptance():
    key = WriterKey("worldmodel")
    book = CoordinateBook(key, RunMode.RULESET_PAUSE)
    eid = book.propose(
        CoordKind.BASTION, Dimension.NETHER, Vec3(120, 70, 80), confidence=0.6, provenance=Provenance.PIXEL_OVERLAY, stamp=Stamp(), proposer="skill"
    )
    assert book.snapshot().query(CoordKind.BASTION) == []
    assert book.snapshot().query(CoordKind.BASTION, include_proposed=True)[0].entry_id == eid
    with pytest.raises(LedgerWriteForbidden):
        book.accept(eid, key=WriterKey("x"))
    book.accept(eid, key=key)
    assert book.snapshot().latest(CoordKind.BASTION).status is EntryStatus.ACCEPTED
    did = book.add(
        CoordKind.DEATH_POINT,
        Dimension.NETHER,
        Vec3(1, 2, 3),
        key=key,
        confidence=1.0,
        provenance=Provenance.DEAD_RECKONED,
        stamp=Stamp(),
        attrs={"cause": "mob"},
    )
    assert book.snapshot().nearest(CoordKind.DEATH_POINT, Vec3(0, 0, 0), Dimension.NETHER).entry_id == did


def test_milestones_need_evidence_and_supervisor_key():
    key = WriterKey("supervisor")
    ml = MilestoneLedger(key, RunMode.RULESET_PAUSE)
    with pytest.raises(EvidenceRequired):
        ml.record("portal.lit", "portal", [], key=key, stamp=Stamp())
    with pytest.raises(EvidenceRequired):
        ml.record("portal.lit", "portal", [ev(Provenance.SIM)], key=key, stamp=Stamp())
    ml.record("portal.lit", "portal", [ev(Provenance.PIXEL_DETECTOR)], key=key, stamp=Stamp())
    assert ml.reached("portal.lit") and ml.snapshot().reached("portal.lit")
