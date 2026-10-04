"""Directive parsing fixtures: valid, out of bounds, unknown fields, unknown skills, deadlines, notes."""

from __future__ import annotations

import json
from typing import Any

import pytest

from rsg.core.directive import Directive, ObjectiveSpec, RiskPolicy, RiskPolicyUpdate
from rsg.core.stamp import Stamp
from rsg.strategist.parse import (
    DIRECTIVE_OUTPUT_SCHEMA,
    LessonNote,
    ParseContext,
    RejectReason,
    directive_output_schema,
    parse_directive,
    wire_from_directive,
)

OFFERED = frozenset({"nether.booth_barter", "nether.enderman_cell_hunt", "survival.eat"})


@pytest.fixture
def ctx(phase_table) -> ParseContext:
    return ParseContext(
        model_id="claude-opus-5-5",
        stage_epoch=2,
        offered_skills=OFFERED,
        phase_table=phase_table,
        known_routes=frozenset({"pearls.barter", "pearls.warped_forest_endermen"}),
        evidence_refs=frozenset({"event:7", "event:9"}),
        issued_at=Stamp(tick=1200, wall=60.0),
    )


def _parse(obj: Any, ctx: ParseContext):
    return parse_directive(obj if isinstance(obj, str) else json.dumps(obj), ctx)


def test_valid_directive_is_stamped_from_the_request(wire, ctx):
    res = _parse(wire(), ctx)
    assert res.ok and res.rejection is None
    d = res.directive
    assert isinstance(d, Directive)
    assert d.model_id == "claude-opus-5-5" and d.based_on_stage_epoch == 2 and d.issued_at == Stamp(tick=1200, wall=60.0)
    assert d.stage == "pearls"
    assert d.objectives[0] == ObjectiveSpec(kind="milestone", target="pearls.pearls_14", priority=9)
    assert d.objectives[1].params == {"max_ingots": 64}
    assert d.preferred_skills == ("nether.booth_barter",) and d.option_bias == {"survival.eat": 0.3}
    assert d.risk_policy is None and d.deadline_adjustments == ()


def test_model_cannot_choose_its_own_epoch_or_model_id(wire, ctx):
    res = _parse(wire(based_on_stage_epoch=99), ctx)
    assert not res.ok and res.rejection.reason is RejectReason.UNKNOWN_FIELD
    res = _parse(wire(model_id="evil"), ctx)
    assert res.rejection.reason is RejectReason.UNKNOWN_FIELD


def test_risk_policy_within_bounds_and_nulls_kept(wire, ctx):
    risk = {k: None for k in RiskPolicy.model_fields}
    risk.update(retreat_health_hp=14.0, creeper_retreat_blocks=9, max_hostiles_engaged=1)
    res = _parse(wire(risk_policy=risk), ctx)
    assert res.ok
    assert res.directive.risk_policy == RiskPolicyUpdate(retreat_health_hp=14.0, creeper_retreat_blocks=9.0, max_hostiles_engaged=1)
    all_null = _parse(wire(risk_policy={k: None for k in RiskPolicy.model_fields}), ctx)
    assert all_null.ok and all_null.directive.risk_policy is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("creeper_retreat_blocks", 3.0),  # below the 7-block fuse-cancel floor
        ("alarm_health_drop_hp", 8.0),  # alarm loosened past 4 HP
        ("pre_fight_min_hunger", 10),
        ("max_voluntary_drop_blocks", 6),
    ],
)
def test_out_of_bounds_risk_rejects_the_whole_directive(wire, ctx, field, value):
    risk = {k: None for k in RiskPolicy.model_fields}
    risk[field] = value
    res = _parse(wire(risk_policy=risk), ctx)
    assert res.directive is None
    assert res.rejection.reason is RejectReason.OUT_OF_BOUNDS
    assert res.rejection.reason.dropped_reason == "out_of_bounds"


def test_bias_out_of_range_is_out_of_bounds(wire, ctx):
    res = _parse(wire(option_bias=[{"skill": "survival.eat", "bias": 1.5}]), ctx)
    assert res.rejection.reason is RejectReason.OUT_OF_BOUNDS


@pytest.mark.parametrize(
    "over",
    [
        {"delete_deadlines": ["ow.dusk"]},  # a directive cannot delete deadlines
        {"disable_gates": True},
        {"objectives": [{"kind": "milestone", "target": "pearls.pearls_14", "priority": 9, "params": [], "extra": 1}]},
    ],
)
def test_unknown_fields_are_rejected(wire, ctx, over):
    res = _parse(wire(**over), ctx)
    assert res.rejection.reason is RejectReason.UNKNOWN_FIELD
    assert res.rejection.reason.dropped_reason == "invalid"


def test_unknown_risk_field_is_rejected(wire, ctx):
    risk = {k: None for k in RiskPolicy.model_fields}
    risk["ban_bastions"] = 1
    res = _parse(wire(risk_policy=risk), ctx)
    assert res.rejection.reason is RejectReason.UNKNOWN_FIELD


@pytest.mark.parametrize(
    "over",
    [
        {"preferred_skills": ["nether.loot_bastion"]},  # removed by a gate, not offered
        {"option_bias": [{"skill": "overworld.sword_fight", "bias": 0.5}]},
    ],
)
def test_only_offered_skills_may_be_preferred_or_biased(wire, ctx, over):
    res = _parse(wire(**over), ctx)
    assert res.rejection.reason is RejectReason.UNKNOWN_SKILL
    assert res.rejection.reason.dropped_reason == "unknown_skill"


def test_deadline_adjustments_respect_declared_bounds(wire, ctx):
    ok = _parse(wire(deadline_adjustments=[{"deadline_id": "pearls.barter_budget", "threshold": 14}]), ctx)
    assert ok.ok and ok.directive.deadline_adjustments[0].threshold == 14.0
    out = _parse(wire(deadline_adjustments=[{"deadline_id": "pearls.barter_budget", "threshold": 40}]), ctx)
    assert out.rejection.reason is RejectReason.OUT_OF_BOUNDS
    fixed = _parse(wire(deadline_adjustments=[{"deadline_id": "pearls.stables", "threshold": 1}]), ctx)
    assert fixed.rejection.reason is RejectReason.FIXED_DEADLINE and fixed.rejection.reason.dropped_reason == "out_of_bounds"
    unknown = _parse(wire(deadline_adjustments=[{"deadline_id": "pearls.forever", "threshold": 1}]), ctx)
    assert unknown.rejection.reason is RejectReason.UNKNOWN_DEADLINE
    dup = _parse(
        wire(deadline_adjustments=[{"deadline_id": "pearls.barter_budget", "threshold": 12}, {"deadline_id": "pearls.barter_budget", "threshold": 13}]),
        ctx,
    )
    assert dup.rejection.reason is RejectReason.SCHEMA


@pytest.mark.parametrize(
    "objective",
    [
        {"kind": "milestone", "target": "pearls.pearls_99", "priority": 5, "params": []},
        {"kind": "route", "target": "pearls.teleport", "priority": 5, "params": []},
        {"kind": "skill", "target": "barter", "priority": 5, "params": []},
    ],
)
def test_unknown_objective_targets_are_rejected(wire, ctx, objective):
    res = _parse(wire(objectives=[objective]), ctx)
    assert res.rejection.reason is RejectReason.UNKNOWN_TARGET


def test_core_directive_limits_apply(wire, ctx):
    many = [{"kind": "explore", "target": f"area{i}", "priority": 5, "params": []} for i in range(6)]
    assert _parse(wire(objectives=many), ctx).rejection.reason is RejectReason.SCHEMA
    assert _parse(wire(rationale="x" * 801), ctx).rejection.reason is RejectReason.SCHEMA
    bad_priority = [{"kind": "explore", "target": "a", "priority": 11, "params": []}]
    assert _parse(wire(objectives=bad_priority), ctx).rejection.reason is RejectReason.OUT_OF_BOUNDS


@pytest.mark.parametrize(
    "text,reason",
    [
        (None, RejectReason.EMPTY),
        ("   ", RejectReason.EMPTY),
        ('{"stage": "pearls",', RejectReason.NOT_JSON),
        ("[1, 2]", RejectReason.SCHEMA),
        ('{"stage": "the_moon"}', RejectReason.SCHEMA),
        ('{"objectives": []}', RejectReason.SCHEMA),
    ],
)
def test_garbage_is_rejected_not_repaired(ctx, text, reason):
    res = parse_directive(text, ctx)
    assert res.directive is None and res.rejection.reason is reason


def test_no_type_coercion(wire, ctx):
    # a number given as a string is not silently converted
    risk = {k: None for k in RiskPolicy.model_fields}
    risk["retreat_health_hp"] = "14"
    assert _parse(wire(risk_policy=risk), ctx).rejection.reason is RejectReason.SCHEMA
    assert _parse(wire(objectives=[{"kind": "explore", "target": "a", "priority": "9", "params": []}]), ctx).rejection.reason is RejectReason.SCHEMA


def test_missing_optional_collections_default_empty(ctx):
    res = parse_directive('{"stage": "pearls"}', ctx)
    assert res.ok and res.directive.objectives == () and res.directive.rationale == ""


def test_lesson_notes_need_cited_evidence(wire, ctx):
    notes = [
        {"kind": "warning", "text": "Booth window must face solid floor.", "evidence_refs": ["event:7"], "phase": "pearls"},
        {"kind": "observation", "text": "Uncited belief.", "evidence_refs": [], "phase": None},
        {"kind": "observation", "text": "Cites a ref from elsewhere.", "evidence_refs": ["event:1234"], "phase": None},
        {"kind": "observation", "text": "x" * 301, "evidence_refs": ["event:9"], "phase": None},
    ]
    res = _parse(wire(lesson_notes=notes), ctx)
    assert res.ok
    assert res.lesson_notes == (LessonNote(kind="warning", text="Booth window must face solid floor.", evidence_refs=("event:7",), phase="pearls"),)
    assert len(res.dropped_notes) == 3


def test_round_trip_through_the_wire_format(ctx):
    d = Directive(
        model_id="m",
        based_on_stage_epoch=2,
        stage="pearls",
        objectives=(ObjectiveSpec(kind="route", target="pearls.warped_forest_endermen", priority=8),),
        risk_policy=RiskPolicyUpdate(retreat_health_hp=12.0),
        preferred_skills=("nether.enderman_cell_hunt",),
        option_bias={"nether.booth_barter": -0.5},
        rationale="Gold is gone.",
    )
    res = parse_directive(json.dumps(wire_from_directive(d)), ctx)
    assert res.ok
    got = res.directive
    assert (got.stage, got.objectives, got.risk_policy, got.preferred_skills, got.option_bias, got.rationale) == (
        d.stage,
        d.objectives,
        d.risk_policy,
        d.preferred_skills,
        d.option_bias,
        d.rationale,
    )


# --- the schema itself ----------------------------------------------------------------------------------

UNSUPPORTED_KEYWORDS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength", "maxItems", "minItems", "pattern"}


def _walk(node: Any, path: str = "$"):
    if isinstance(node, dict):
        yield path, node
        for k, v in node.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{path}[{i}]")


def test_schema_is_structured_output_compatible():
    """Every object closes additionalProperties and requires all properties (OpenAI strict);
    no numeric / string / array constraint keywords (Anthropic structured outputs)."""
    for path, node in _walk(DIRECTIVE_OUTPUT_SCHEMA):
        if node.get("type") == "object":
            assert node.get("additionalProperties") is False, path
            assert sorted(node["required"]) == sorted(node["properties"]), path
        bad = UNSUPPORTED_KEYWORDS & set(node)
        # 'properties' maps may legitimately contain a property literally named like a keyword
        if bad and not path.endswith(".properties"):
            pytest.fail(f"{path} uses unsupported keywords {bad}")


def test_schema_is_deterministic_and_covers_every_risk_field():
    assert directive_output_schema() == DIRECTIVE_OUTPUT_SCHEMA
    assert json.dumps(directive_output_schema()) == json.dumps(DIRECTIVE_OUTPUT_SCHEMA)
    risk = DIRECTIVE_OUTPUT_SCHEMA["properties"]["risk_policy"]["anyOf"][0]["properties"]
    assert set(risk) == set(RiskPolicy.model_fields)
    assert "7 to 12" in risk["creeper_retreat_blocks"]["description"]
    assert risk["pre_fight_min_hunger"]["anyOf"][0]["type"] == "integer"



@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_non_finite_numbers_are_rejected_everywhere(wire, ctx, raw):
    deadline = json.dumps(wire(deadline_adjustments=[{"deadline_id": "pearls.barter_budget", "threshold": 12.0}])).replace("12.0", raw)
    res = parse_directive(deadline, ctx)
    assert not res.ok and res.rejection.reason is RejectReason.OUT_OF_BOUNDS and "finite" in res.rejection.detail
    bias = json.dumps(wire()).replace('"bias": 0.3', f'"bias": {raw}')
    assert parse_directive(bias, ctx).rejection.reason is RejectReason.OUT_OF_BOUNDS


def test_nan_is_rejected_even_without_a_phase_table(wire):
    bare = ParseContext(model_id="m", stage_epoch=2, offered_skills=OFFERED)
    text = json.dumps(wire(objectives=[], deadline_adjustments=[{"deadline_id": "x", "threshold": 1.0}])).replace("1.0", "NaN")
    res = parse_directive(text, bare)
    assert not res.ok and res.rejection.reason is RejectReason.OUT_OF_BOUNDS


def test_without_a_phase_table_deadlines_and_milestones_fail_closed(wire):
    bare = ParseContext(model_id="m", stage_epoch=2, offered_skills=OFFERED)
    res = _parse(wire(objectives=[], deadline_adjustments=[{"deadline_id": "pearls.barter_budget", "threshold": 12.0}]), bare)
    assert res.rejection.reason is RejectReason.UNKNOWN_DEADLINE and "no phase table" in res.rejection.detail
    res = _parse(wire(objectives=[{"kind": "milestone", "target": "pearls.pearls_14", "priority": 9, "params": []}]), bare)
    assert res.rejection.reason is RejectReason.UNKNOWN_TARGET and "no phase table" in res.rejection.detail
    res = _parse(wire(objectives=[{"kind": "route", "target": "pearls.barter", "priority": 9, "params": []}]), bare)
    assert res.rejection.reason is RejectReason.UNKNOWN_TARGET and "no known routes" in res.rejection.detail
    ok = _parse(wire(objectives=[{"kind": "item_target", "target": "minecraft:ender_pearl", "priority": 9, "params": []}]), bare)
    assert ok.ok  # ids that need no table still parse
