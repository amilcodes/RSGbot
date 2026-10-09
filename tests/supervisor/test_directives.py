"""Directive gate: stale epochs, bounds, offered-only preferences, the risk policy in force."""

from rsg.core.directive import DeadlineAdjustment, ObjectiveSpec, RiskPolicyUpdate
from rsg.core.events import DirectiveDropped, DirectiveReceived
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import PhaseId
from rsg.supervisor import SupervisorConfig
from rsg.supervisor.clock import TICKS_PER_MINUTE
from rsg.supervisor.events import DirectivePartDropped
from rsg.supervisor.testing import inventory, make_directive, make_supervisor, sup_view

from .test_predicates import KIT


def of(sink, cls):
    return [e for e in sink.events if isinstance(e, cls)]


def offered(sup, *names):
    return OptionSet(view_seq=1, stage_epoch=sup.stage_epoch, phase=sup.phase.value, offered=tuple(OfferedOption(skill=n, summary=n) for n in names))


def test_stale_epoch_is_dropped():
    sup, _bus, sink = make_supervisor()
    d = make_directive(sup)
    sup.tick(sup_view(0, inventory_snapshot=inventory(KIT)))
    assert sup.stage_epoch == 1
    v = sup.directives.submit(d)
    assert not v.accepted
    assert of(sink, DirectiveDropped)[-1].reason == "stale_epoch"
    assert sup.directive() is None


def test_stage_mismatch_and_garbage_are_invalid():
    sup, _bus, sink = make_supervisor()
    assert not sup.directives.submit(make_directive(sup, stage="pearls")).accepted
    assert not sup.directives.submit({"stage": "overworld_kit"}).accepted
    assert [e.reason for e in of(sink, DirectiveDropped)] == ["invalid", "invalid"]


def test_accepted_directive_applies_risk_and_deadlines():
    sup, _bus, sink = make_supervisor()
    d = make_directive(
        sup,
        risk_policy=RiskPolicyUpdate(retreat_health_hp=12, creeper_retreat_blocks=9),
        deadline_adjustments=(DeadlineAdjustment(deadline_id="ow.iron_deadline", threshold=7.0),),
    )
    v = sup.directives.submit(d)
    assert v.accepted and v.reason == "ok"
    assert sup.policy_in_force.retreat_health_hp == 12 and sup.policy_in_force.creeper_retreat_blocks == 9
    assert sup.clock.threshold("ow.iron_deadline") == 7.0
    assert of(sink, DirectiveReceived)[-1].accepted
    assert sup.directive().directive_id == d.directive_id
    # the risk policy persists after the directive goes stale; the directive does not
    sup.tick(sup_view(0, inventory_snapshot=inventory(KIT)))
    assert sup.directive() is None and sup.policy_in_force.retreat_health_hp == 12


def test_out_of_bounds_adjustments_are_stripped_not_applied():
    sup, _bus, sink = make_supervisor()
    d = make_directive(
        sup,
        deadline_adjustments=(
            DeadlineAdjustment(deadline_id="ow.iron_deadline", threshold=20.0),  # out of [6, 9]
            DeadlineAdjustment(deadline_id="fortress.low_health", threshold=5.0),  # fixed
            DeadlineAdjustment(deadline_id="ow.kit_deadline", threshold=13.0),  # fine
            DeadlineAdjustment(deadline_id="ow.nonexistent", threshold=1.0),
        ),
    )
    v = sup.directives.submit(d)
    assert v.accepted and v.reason.startswith("partial")
    reasons = {(p.item, p.reason) for p in of(sink, DirectivePartDropped)}
    assert ("ow.iron_deadline", "out_of_bounds") in reasons
    assert ("fortress.low_health", "out_of_bounds") in reasons
    assert ("ow.nonexistent", "invalid") in reasons
    assert sup.clock.threshold("ow.iron_deadline") == 8.0
    assert sup.clock.threshold("ow.kit_deadline") == 13.0
    assert [a.deadline_id for a in sup.directive().deadline_adjustments] == ["ow.kit_deadline"]


def test_adjusting_a_deadline_that_already_fired_is_inactive():
    sup, _bus, sink = make_supervisor()
    sup.tick(sup_view(8 * TICKS_PER_MINUTE, inventory_snapshot=inventory({"minecraft:dirt": 1, "minecraft:stone_pickaxe": 1})))  # past the early-game hold
    v = sup.directives.submit(make_directive(sup, deadline_adjustments=(DeadlineAdjustment(deadline_id="ow.iron_deadline", threshold=9.0),)))
    assert ("deadline_adjustments", "ow.iron_deadline", "inactive") in v.dropped_parts


def test_preferred_skills_must_have_been_offered():
    sup, _bus, sink = make_supervisor(skill_names=lambda: ["overworld.craft_kit", "overworld.staircase_down"])
    os_ = offered(sup, "overworld.craft_kit")
    sup.directives.set_offered_source(lambda: os_)
    v = sup.directives.submit(
        make_directive(sup, preferred_skills=("overworld.craft_kit", "overworld.staircase_down", "nether.booth_barter"), option_bias={"overworld.craft_kit": 0.5, "made.up": 1.0})
    )
    assert v.accepted
    assert sup.directive().preferred_skills == ("overworld.craft_kit",)
    assert sup.directive().option_bias == {"overworld.craft_kit": 0.5}
    dropped = {(p.part, p.item) for p in of(sink, DirectivePartDropped)}
    assert ("preferred_skills", "overworld.staircase_down") in dropped and ("option_bias", "made.up") in dropped


def test_option_set_from_an_older_epoch_offers_nothing():
    sup, _bus, _sink = make_supervisor()
    stale = OptionSet(view_seq=1, stage_epoch=sup.stage_epoch + 5, phase="x", offered=(OfferedOption(skill="a.b", summary="x"),))
    sup.directives.set_offered_source(lambda: stale)
    assert sup.directives.submit(make_directive(sup, preferred_skills=("a.b",))).directive.preferred_skills == ()


def test_objectives_validated_and_routes_switched():
    sup, _bus, _sink = make_supervisor(
        skill_names=lambda: ["overworld.craft_kit"], phase_routes={"overworld_kit": ["overworld.structure_start", "overworld.structureless"]}
    )
    sup.tick(sup_view(0))
    d = make_directive(
        sup,
        objectives=(
            ObjectiveSpec(kind="skill", target="overworld.craft_kit"),
            ObjectiveSpec(kind="skill", target="overworld.nope"),
            ObjectiveSpec(kind="milestone", target="ow.diamonds"),
            ObjectiveSpec(kind="route", target="overworld.structureless", priority=9),
            ObjectiveSpec(kind="explore", target="shipwreck"),
        ),
    )
    v = sup.directives.submit(d)
    kept = [(o.kind, o.target) for o in v.directive.objectives]
    assert ("skill", "overworld.nope") not in kept and ("milestone", "ow.diamonds") not in kept
    assert ("skill", "overworld.craft_kit") in kept
    v2 = sup.directives.submit(make_directive(sup, objectives=(ObjectiveSpec(kind="milestone", target="ow.iron_8"),)))
    assert [(o.kind, o.target) for o in v2.directive.objectives] == [("milestone", "ow.iron_8")]
    assert sup.clock.active_routes() == ("overworld.structureless",)
    assert sup.ctx.structure_choice == "shipwreck"


def test_strict_mode_drops_the_whole_directive():
    sup, _bus, sink = make_supervisor(config=SupervisorConfig(strict_directives=True))
    v = sup.directives.submit(
        make_directive(sup, risk_policy=RiskPolicyUpdate(retreat_health_hp=12), deadline_adjustments=(DeadlineAdjustment(deadline_id="ow.iron_deadline", threshold=20.0),))
    )
    assert not v.accepted
    assert of(sink, DirectiveDropped)[-1].reason == "out_of_bounds"
    assert sup.policy_in_force.retreat_health_hp == 10  # nothing applied
    assert sup.clock.threshold("ow.iron_deadline") == 8.0


def test_directive_cannot_carry_structural_fields():
    import pytest
    from pydantic import ValidationError

    sup, _bus, _sink = make_supervisor()
    with pytest.raises(ValidationError):
        make_directive(sup, delete_deadlines=["ow.dusk"])
    with pytest.raises(ValidationError):
        RiskPolicyUpdate(creeper_retreat_blocks=3)  # below the playbook floor
    assert PhaseId(sup.phase) is PhaseId.OVERWORLD_KIT
