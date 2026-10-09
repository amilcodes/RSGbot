"""2026-10-09 [portal-pure]: a model-led run casts and enters the portal while the kit phase still waits for a shield,
a boat and a bed (live FULL_to_nether: the phase stayed ``overworld_kit`` all night). The milestones a skill proves are
facts in any phase; the phase order still gates the inventory and count state checks (pearls in the kit phase)."""

from rsg.core.knowledge import PhaseId
from rsg.core.observation import F3Readout
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.units import Dimension, Vec3
from rsg.supervisor.testing import evidence, inventory, make_spec, make_supervisor, sup_view


def _call(skill: str) -> SkillCall:
    return SkillCall(skill=skill, tick_budget=100, issued_by=Issuer.ARBITER, stage_epoch=0)


def test_a_cast_frame_is_credited_while_the_kit_phase_runs():
    sup, _bus, _sink = make_supervisor()  # overworld_kit
    assert sup.phase is PhaseId.OVERWORLD_KIT
    for skill, ms in (("portal.find_lava", "portal.lava_found"), ("portal.cast", "portal.frame_cast"), ("portal.light", "portal.lit")):
        spec = make_spec(skill, milestones=[ms])
        call = _call(skill)
        assert sup.on_outcome(call, Outcome.succeeded(call, [evidence()]), sup_view(0), spec=spec) == [ms]
        assert sup.milestones.reached(ms)
    assert sup.phase is PhaseId.OVERWORLD_KIT  # the phase clock is not moved


def test_failed_outcomes_still_credit_nothing_in_any_phase():
    sup, _bus, _sink = make_supervisor()
    spec = make_spec("portal.cast", milestones=["portal.frame_cast"])
    call = _call("portal.cast")
    assert sup.on_outcome(call, Outcome.failed(call, "portal.no_water"), sup_view(0), spec=spec) == []
    assert not sup.milestones.reached("portal.frame_cast")


def test_entering_the_nether_is_credited_from_the_f3_line_in_the_kit_phase():
    sup, _bus, _sink = make_supervisor()
    ow = F3Readout(dimension=Dimension.OVERWORLD, xyz=Vec3(0, 64, 0))
    assert "portal.entered_nether" not in sup.tick(sup_view(0, f3=ow)).credited
    nether = F3Readout(dimension=Dimension.NETHER, xyz=Vec3(0, 64, 0))
    assert "portal.entered_nether" in sup.tick(sup_view(40, f3=nether)).credited


def test_count_milestones_of_later_phases_still_wait_for_their_phase():
    sup, _bus, _sink = make_supervisor()
    r = sup.tick(sup_view(0, inventory_snapshot=inventory({"minecraft:ender_pearl": 14})))
    assert "pearls.pearls_12" not in r.credited
