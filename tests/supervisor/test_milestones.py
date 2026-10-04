"""Milestones are credited only on evidence the run mode accepts, by the supervisor alone."""

import pytest

from rsg.core.errors import LedgerWriteForbidden
from rsg.core.events import MilestoneReached
from rsg.core.knowledge import PhaseId, load_phase_table
from rsg.core.ledger import CoordKind, WriterKey
from rsg.core.observation import F3Readout
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.units import Dimension, Vec3
from rsg.supervisor import STATE_CHECKS
from rsg.supervisor.events import MilestoneRefused
from rsg.supervisor.testing import coord, evidence, inventory, make_spec, make_supervisor, sup_view


def of(sink, cls):
    return [e for e in sink.events if isinstance(e, cls)]


def test_state_checks_name_real_milestones():
    all_ms = {m for p in load_phase_table().phases for m in p.milestones}
    assert set(STATE_CHECKS) <= all_ms


def test_counted_milestones_from_inventory():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    r = sup.tick(sup_view(0, inventory_snapshot=inventory({"minecraft:ender_pearl": 14})))
    assert {"pearls.pearls_12", "pearls.pearls_14"} <= set(r.credited)
    assert "pearls.pearls_16" not in r.credited
    rec = next(x for x in sup.milestones.snapshot().records if x.milestone_id == "pearls.pearls_14")
    assert rec.phase == "pearls" and rec.evidence[0].provenance is Provenance.SIM
    assert {e.milestone_id for e in of(sink, MilestoneReached)} >= {"pearls.pearls_12", "pearls.pearls_14"}


def test_later_phase_milestones_wait_for_their_phase():
    sup, _bus, _sink = make_supervisor()
    r = sup.tick(sup_view(0, inventory_snapshot=inventory({"minecraft:ender_pearl": 14, "minecraft:oak_log": 2})))
    assert "ow.logs" in r.credited and "pearls.pearls_12" not in r.credited


def test_derived_provenance_is_never_evidence():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.NETHER_SEARCH)
    est = coord(CoordKind.BASTION, Dimension.NETHER, Vec3(300, 70, 10), provenance=Provenance.CALCULATED)
    r = sup.tick(sup_view(0, coords=[est]))
    assert "nether.bastion_bearing" not in r.credited
    assert any(e.milestone_id == "nether.bastion_bearing" for e in of(sink, MilestoneRefused))
    seen = coord(CoordKind.BASTION, Dimension.NETHER, Vec3(300, 70, 10), provenance=Provenance.PIXEL_DETECTOR, entry_id="bastion-2")
    r = sup.tick(sup_view(40, coords=[est, seen]))
    assert "nether.bastion_bearing" in r.credited


def _call(skill):
    return SkillCall(skill=skill, tick_budget=100, issued_by=Issuer.ARBITER, stage_epoch=0)


def test_outcome_credits_the_skill_milestones_of_the_phase():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PORTAL)
    spec = make_spec("portal.cast", milestones=["portal.frame_cast", "portal.lit", "ow.bucket"])
    call = _call("portal.cast")
    no_bucket = sup_view(0, inventory_snapshot=inventory({"minecraft:dirt": 1}))
    got = sup.on_outcome(call, Outcome.succeeded(call, [evidence()]), no_bucket, spec=spec)
    assert set(got) == {"portal.frame_cast", "portal.lit"}  # ow.bucket's state check contradicts the outcome
    # an unknown inventory does not contradict: the outcome's evidence carries it
    assert sup.on_outcome(call, Outcome.succeeded(call, [evidence()]), sup_view(0), spec=spec) == ["ow.bucket"]


def test_unverified_or_failed_outcomes_credit_nothing():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PORTAL)
    spec = make_spec("portal.cast", milestones=["portal.lit"])
    call = _call("portal.cast")
    assert sup.on_outcome(call, Outcome.unverified(call), sup_view(0), spec=spec) == []
    assert sup.on_outcome(call, Outcome.failed(call, "core.timeout"), sup_view(0), spec=spec) == []
    assert not sup.milestones.reached("portal.lit")


def test_ruleset_mode_refuses_sim_evidence_and_accepts_pixels():
    sup, _bus, sink = make_supervisor(mode=RunMode.RULESET_PAUSE, start_phase=PhaseId.PORTAL)
    spec = make_spec("portal.cast", milestones=["portal.lit"])
    call = _call("portal.cast")
    assert sup.on_outcome(call, Outcome.succeeded(call, [evidence(Provenance.SIM)]), sup_view(0, mode=RunMode.RULESET_PAUSE, provenance=Provenance.PIXEL_HUD), spec=spec) == []
    refused = of(sink, MilestoneRefused)
    assert refused and refused[-1].milestone_id == "portal.lit" and "ruleset_pause" in refused[-1].reason
    assert sup.milestones.snapshot().records == ()
    got = sup.on_outcome(call, Outcome.succeeded(call, [evidence(Provenance.PIXEL_OVERLAY)]), sup_view(0, mode=RunMode.RULESET_PAUSE, provenance=Provenance.PIXEL_HUD), spec=spec)
    assert got == ["portal.lit"]


def test_ruleset_state_credit_uses_pixel_inventory_evidence():
    sup, _bus, _sink = make_supervisor(mode=RunMode.RULESET_PAUSE)
    v = sup_view(0, mode=RunMode.RULESET_PAUSE, provenance=Provenance.PIXEL_HUD, inventory_snapshot=inventory({"minecraft:oak_log": 3}, provenance=Provenance.PIXEL_GUI))
    assert "ow.logs" in sup.tick(v).credited


def test_end_arrival_is_recorded_on_every_entry():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.END_ARRIVAL)
    end = F3Readout(dimension=Dimension.END, xyz=Vec3(100, 50, 0))
    ow = F3Readout(dimension=Dimension.OVERWORLD, xyz=Vec3(0, 64, 0))
    sup.tick(sup_view(0, f3=end))
    sup.tick(sup_view(40, f3=end))
    sup.tick(sup_view(80, f3=ow))
    sup.tick(sup_view(120, f3=end))
    assert sup.milestones.snapshot().ids().count("end.arrived") == 2


def test_only_the_supervisor_key_writes_the_ledger():
    sup, _bus, _sink = make_supervisor()
    with pytest.raises(LedgerWriteForbidden):
        sup.milestones.record("ow.logs", "overworld_kit", [evidence()], key=WriterKey("rsg.supervisor"), stamp=sup_view(0).stamp)


def _ring_view(*, f3, position=None):
    from rsg.core.observation import Reading
    from rsg.core.stamp import Stamp
    from rsg.supervisor.testing import reading

    kw = dict(mode=RunMode.RULESET_PAUSE, provenance=Provenance.PIXEL_OVERLAY, dimension=reading(Dimension.END, Provenance.PIXEL_OVERLAY))
    if position is not None:
        kw["position"] = position
    v = sup_view(0, **kw)
    return v.evolve(f3=f3 if isinstance(f3, Reading) else Reading.unknown(provenance=Provenance.PIXEL_OVERLAY, stamp=Stamp(tick=0, wall=0.0), source="perception.overlay.f3"))


def test_inside_ring_not_credited_from_a_dead_reckoned_position_in_ruleset_mode():
    from rsg.supervisor.testing import reading

    sup, _bus, _sink = make_supervisor(mode=RunMode.RULESET_PAUSE, start_phase=PhaseId.END_ARRIVAL)
    dr = reading(Vec3(10, 64, 10), Provenance.DEAD_RECKONED, source="worldmodel.dead_reckoning")
    r = sup.tick(_ring_view(f3=None, position=dr))
    assert "end.inside_ring" not in r.credited and not sup.milestones.reached("end.inside_ring")


def test_inside_ring_credited_with_the_f3_reading_that_measured_it():
    from rsg.supervisor.testing import reading

    sup, _bus, _sink = make_supervisor(mode=RunMode.RULESET_PAUSE, start_phase=PhaseId.END_ARRIVAL)
    dr = reading(Vec3(500, 64, 500), Provenance.DEAD_RECKONED)  # stale fused estimate, outside the ring
    f3 = reading(F3Readout(dimension=Dimension.END, xyz=Vec3(10, 64, 10)), Provenance.PIXEL_OVERLAY, source="perception.overlay.f3")
    r = sup.tick(_ring_view(f3=f3, position=dr))
    # the predicate prefers the fused position (outside): no credit until they agree
    assert "end.inside_ring" not in r.credited
    pix = reading(Vec3(10, 64, 10), Provenance.PIXEL_OVERLAY, source="perception.overlay.f3")
    sup2, _b, _s = make_supervisor(mode=RunMode.RULESET_PAUSE, start_phase=PhaseId.END_ARRIVAL)
    r = sup2.tick(_ring_view(f3=f3, position=pix))
    assert "end.inside_ring" in r.credited
    rec = next(x for x in sup2.milestones.snapshot().records if x.milestone_id == "end.inside_ring")
    assert all(e.provenance is Provenance.PIXEL_OVERLAY for e in rec.evidence)
