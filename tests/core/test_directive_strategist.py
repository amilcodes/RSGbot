import pytest
from pydantic import ValidationError

from rsg.core.arbiter import ArbiterDecision, ArbiterKind, ArbiterStatus, validate_decision
from rsg.core.directive import Directive, RiskPolicy, RiskPolicyUpdate
from rsg.core.errors import ContractViolation, StaleDirective
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.outcome import Issuer, SkillCall
from rsg.core.strategist import (
    CONTEXT_ORDER,
    CONTEXT_TOKEN_BUDGET,
    TOP_LEVEL_GOAL,
    ContextSection,
    StrategistRequest,
    StrategistTrigger,
)


def test_risk_policy_bounds_cannot_ban_or_loosen_past_floors():
    rp = RiskPolicy()
    assert rp.creeper_retreat_blocks == 7.0 and rp.alarm_health_drop_hp == 4.0
    with pytest.raises(ValidationError):
        RiskPolicyUpdate(creeper_retreat_blocks=3.0)  # below the 7-block fuse-cancel floor
    with pytest.raises(ValidationError):
        RiskPolicyUpdate(alarm_health_drop_hp=8.0)  # alarm cannot be loosened past 4 HP
    with pytest.raises(ValidationError):
        RiskPolicyUpdate(pre_fight_min_hunger=10)
    tightened = rp.apply(RiskPolicyUpdate(retreat_health_hp=14.0, alarm_health_drop_hp=2.0))
    assert tightened.retreat_health_hp == 14.0 and tightened.alarm_health_drop_hp == 2.0
    bounds = RiskPolicy.bounds()
    assert bounds["creeper_retreat_blocks"] == (7.0, 12.0)
    assert all(not isinstance(v, bool) for v in RiskPolicy().model_dump().values())  # numbers, never bans


def test_directive_schema_forbids_extra_fields_and_detects_staleness():
    d = Directive(model_id="claude-opus-5-5", based_on_stage_epoch=3, stage="pearls")
    assert not d.is_stale(3) and d.is_stale(4)
    with pytest.raises(StaleDirective):
        d.require_fresh(4)
    with pytest.raises(ValidationError):
        Directive(model_id="m", based_on_stage_epoch=0, stage="pearls", delete_deadlines=["ow.dusk"])  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        Directive(model_id="m", based_on_stage_epoch=0, stage="pearls", option_bias={"nether.booth_barter": 3.0})


def _request(**over):
    sections = {
        ContextSection.PROTOCOL: "You choose route stages and bounded risk settings.",
        ContextSection.GOAL: f"{TOP_LEVEL_GOAL}\nNext milestone: pearls.pearls_14",
        ContextSection.STATE_DIGEST: "pos 120 70 -40 nether; pearls 6",
        ContextSection.OPTIONS: "nether.booth_barter | survival.eat",
    }
    sections.update(over.pop("sections", {}))
    return StrategistRequest(
        trigger=StrategistTrigger.PERIODIC, stage_epoch=2, view_seq=10, next_milestone="pearls.pearls_14", sections=sections, **over
    )


def test_context_contract_order_goal_and_budget():
    req = _request(sections={ContextSection.TRIGGER: "periodic", ContextSection.LESSONS: "L1: booth window faces solid floor"})
    order = [s for s, _ in req.ordered_sections()]
    assert order == sorted(order) and order[0] is ContextSection.PROTOCOL and order[-1] is ContextSection.TRIGGER
    assert list(CONTEXT_ORDER)[:3] == [ContextSection.PROTOCOL, ContextSection.GOAL, ContextSection.PHASE_CARD]
    assert CONTEXT_ORDER.index(ContextSection.STATE_DIGEST) > CONTEXT_ORDER.index(ContextSection.LESSONS)
    with pytest.raises(ValidationError):
        _request(sections={ContextSection.GOAL: "find pearls"})  # goal not restated
    with pytest.raises(ValidationError):
        _request(sections={ContextSection.STATE_DIGEST: "x" * (CONTEXT_TOKEN_BUDGET * 5)})


def test_arbiter_may_only_choose_offered_options():
    options = OptionSet(view_seq=1, stage_epoch=0, phase="pearls", offered=(OfferedOption(skill="survival.eat", summary="eat"),))
    good = ArbiterDecision(
        status=ArbiterStatus.OK,
        arbiter=ArbiterKind.CODED,
        chosen="survival.eat",
        call=SkillCall(skill="survival.eat", tick_budget=40, issued_by=Issuer.ARBITER, stage_epoch=0),
    )
    assert validate_decision(good, options) is good
    bad = good.model_copy(update={"call": SkillCall(skill="nether.booth_barter", tick_budget=40, issued_by=Issuer.ARBITER, stage_epoch=0), "chosen": "nether.booth_barter"})
    with pytest.raises(ContractViolation):
        validate_decision(bad, options)
