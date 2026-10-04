"""Ruleset-mode views refuse SIM, STATE_LOS and PRIVILEGED readings (and never crash on them)."""

import pytest

from rsg.core.events import RulesetViolationAttempt
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.observation import ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.units import Dimension, Vec3
from rsg.worldmodel import ReadingRefused
from rsg.worldmodel.testing import f3, hud, inventory_screen, make_rig, obs, reading, stamp_at

RULESET_MODES = (RunMode.RULESET_PAUSE, RunMode.RULESET_REALTIME)


@pytest.mark.parametrize("mode", RULESET_MODES)
@pytest.mark.parametrize("prov", [Provenance.SIM, Provenance.STATE_LOS, Provenance.PRIVILEGED])
def test_ruleset_views_refuse_non_pixel_readings(mode, prov):
    rig = make_rig(mode=mode)
    v = rig.wm.update(obs(0, provenance=prov, f3=f3((1.0, 64.0, 1.0)), hud=hud([("ender_pearl", 3)]),
                          screen=inventory_screen({"hotbar.0": ("ender_pearl", 3)})))
    assert v.position.value is None
    assert v.f3.status is ReadingStatus.UNAVAILABLE and "not allowed" in (v.f3.detail or "")
    assert v.hud.status is ReadingStatus.UNAVAILABLE and v.health() is None
    assert v.inventory.known is False
    for _, r in v.iter_readings():
        assert r.provenance not in (Provenance.SIM, Provenance.STATE_LOS, Provenance.PRIVILEGED)
    refused = rig.events(ReadingRefused)
    assert {e.channel for e in refused} == {"f3", "hud", "screen"}
    assert len(rig.events(RulesetViolationAttempt)) == 3
    rig.wm.update(obs(1, provenance=prov, f3=f3((1.0, 64.0, 1.0))))
    assert len(rig.events(ReadingRefused)) == 3  # reported once per (channel, provenance)
    assert rig.wm.diagnostics()["stats"]["readings_refused"] == 4


@pytest.mark.parametrize("mode", RULESET_MODES)
def test_ruleset_views_accept_pixel_readings(mode):
    rig = make_rig(mode=mode)
    v = rig.wm.update(obs(0, provenance=Provenance.PIXEL_OVERLAY, f3=f3((1.0, 64.0, 1.0), Dimension.NETHER)))
    assert v.position.value == Vec3(1.0, 64.0, 1.0) and v.position.provenance is Provenance.PIXEL_OVERLAY
    assert v.dimension.value is Dimension.NETHER
    v = rig.wm.update(obs(4))
    assert v.position.provenance is Provenance.DEAD_RECKONED  # derived, allowed
    assert rig.events(ReadingRefused) == []


def test_rehearsal_accepts_state_los_but_refuses_privileged():
    rig = make_rig(mode=RunMode.REHEARSAL)
    v = rig.wm.update(obs(0, provenance=Provenance.STATE_LOS, f3=f3((1.0, 64.0, 1.0))))
    assert v.position.provenance is Provenance.STATE_LOS
    v = rig.wm.update(obs(1, provenance=Provenance.PRIVILEGED, f3=f3((2.0, 64.0, 1.0))))
    assert v.f3.provenance is Provenance.STATE_LOS  # the earlier STATE_LOS read, carried over
    assert v.position.provenance is Provenance.DEAD_RECKONED and v.position.value == Vec3(1.0, 64.0, 1.0)
    assert [e.provenance for e in rig.events(ReadingRefused)] == ["privileged"]


def test_refused_extras_are_dropped():
    rig = make_rig(mode=RunMode.RULESET_PAUSE)
    v = rig.wm.update(obs(0, extras={"teacher.label": reading(1, tick=0, provenance=Provenance.PRIVILEGED),
                                     "perception.fov": reading(70, tick=0, provenance=Provenance.PIXEL_OVERLAY)}))
    assert "teacher.label" not in v.extras and v.extras["perception.fov"].value == 70


def test_a_proposal_with_refused_provenance_never_breaks_the_view():
    rig = make_rig(mode=RunMode.RULESET_PAUSE)
    rig.wm.update(obs(0, provenance=Provenance.PIXEL_OVERLAY, f3=f3((1.0, 64.0, 1.0))))
    eid = rig.wm.coords.propose(CoordKind.BASTION, Dimension.NETHER, Vec3(0, 70, 0), confidence=1.0,
                                provenance=Provenance.STATE_LOS, stamp=stamp_at(0), proposer="bad.skill")
    v = rig.wm.update(obs(1, provenance=Provenance.PIXEL_OVERLAY, f3=f3((1.0, 64.0, 1.0))))
    assert all(e.entry_id != eid for e in v.coords.entries)  # hidden from the view
    raw = {e.entry_id: e for e in rig.wm.coords.snapshot().entries}
    assert raw[eid].status is EntryStatus.RETIRED  # and retired in the book


def test_milestone_evidence_with_refused_provenance_is_filtered_from_the_view():
    rig = make_rig(mode=RunMode.RULESET_PAUSE)
    good = Evidence(kind=EvidenceKind.READING, provenance=Provenance.PIXEL_OVERLAY, stamp=stamp_at(0), source="t", summary="g")
    bad = Evidence(kind=EvidenceKind.STATE, provenance=Provenance.STATE_LOS, stamp=stamp_at(0), source="t", summary="b")
    rig.milestones.record("portal.lit", "portal", [good, bad], key=rig.supervisor_key, stamp=stamp_at(0))
    v = rig.wm.refresh()
    assert v.milestones.reached("portal.lit")
    assert [e.provenance for e in v.milestones.records[0].evidence] == [Provenance.PIXEL_OVERLAY]


def test_own_derived_extras_are_valid_in_ruleset_views():
    from rsg.core.observation import ScreenState, ScreenType
    from rsg.worldmodel import ARMOR_WORN_EXTRA, PHASE_CLOCK_EXTRA, VERTICAL_UNCERTAINTY_EXTRA
    from rsg.worldmodel.testing import hud, inventory_screen

    rig = make_rig(mode=RunMode.RULESET_PAUSE)
    rig.feed(0, provenance=Provenance.PIXEL_GUI, screen=inventory_screen({"armor.feet": ("golden_boots", 1)}), hud=hud(armor=1),
             f3=f3((0.0, 64.0, 0.0)))
    v = rig.feed(3, provenance=Provenance.PIXEL_HUD, screen=ScreenState(screen=ScreenType.IN_GAME), hud=hud(armor=1))
    assert v.extras[ARMOR_WORN_EXTRA].provenance is Provenance.LEDGER
    assert PHASE_CLOCK_EXTRA in v.extras and VERTICAL_UNCERTAINTY_EXTRA in v.extras
