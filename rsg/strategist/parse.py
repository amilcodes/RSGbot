"""Model output -> :class:`rsg.core.directive.Directive`, or a counted rejection.

The model answers in the *wire* format (:data:`DIRECTIVE_OUTPUT_SCHEMA`), which providers
enforce through structured outputs. The wire format differs from the core ``Directive``
only where structured-output schemas need it: maps become arrays of pairs (``option_bias``,
objective ``params``), every property is required and nullable (OpenAI strict mode), and
numeric bounds live in descriptions (Anthropic's structured outputs do not accept
``minimum``/``maximum``). ``model_id``, ``based_on_stage_epoch`` and ``issued_at`` are not
the model's to choose: they are stamped from the request.

Validation is all-or-nothing. A directive is rejected, never repaired, when:

* the text is empty, not JSON, or not the wire schema (unknown fields included);
* any number anywhere in the answer is not finite (``NaN``, ``Infinity``; Python's ``json``
  and pydantic both accept them);
* a risk setting is outside the core bounds (``RiskPolicyUpdate``), a bias outside [-1, 1],
  or a deadline threshold outside its declared bounds / for a fixed deadline;
* a preferred or biased skill was not offered in this call's OPTIONS;
* a milestone or route objective names an id that does not exist;
* there is nothing to validate against: a deadline adjustment or milestone objective when the
  parse context has no phase table, a route objective when it has no known routes (fail
  closed: the supervisor's gate re-validates, but this layer never waves an id through);
* the core ``Directive`` model refuses it (too many objectives, rationale too long ...).

Lesson notes ride along: each must cite at least one evidence ref that the request listed
(TRIGGER events); uncited notes are dropped (reported, not fatal).
"""

from __future__ import annotations

import dataclasses
import json
import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rsg.core.directive import DeadlineAdjustment, Directive, ObjectiveSpec, RiskPolicy, RiskPolicyUpdate
from rsg.core.knowledge import PhaseId, PhaseTable
from rsg.core.skill import SKILL_NAME_RE
from rsg.core.stamp import Stamp

MAX_LESSON_NOTES = 2
LESSON_NOTE_MAX_CHARS = 300
OBJECTIVE_KINDS: tuple[str, ...] = ("milestone", "item_target", "skill", "explore", "route")
NOTE_KINDS: tuple[str, ...] = ("observation", "procedure", "warning")
BOUND_ERROR_TYPES = frozenset({"greater_than_equal", "less_than_equal", "greater_than", "less_than"})


# --- wire models ----------------------------------------------------------------------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class WireParam(_Wire):
    key: str
    value: str | int | float | bool


class WireObjective(_Wire):
    kind: Literal["milestone", "item_target", "skill", "explore", "route"]
    target: str
    priority: int = 5
    params: list[WireParam] = Field(default_factory=list)


class WireDeadline(_Wire):
    deadline_id: str
    threshold: float


class WireBias(_Wire):
    skill: str
    bias: float


class WireLessonNote(_Wire):
    kind: Literal["observation", "procedure", "warning"]
    text: str
    evidence_refs: list[str] = Field(default_factory=list)
    phase: PhaseId | None = None


def _risk_wire_model() -> type[_Wire]:
    """A wire model with every RiskPolicyUpdate field as an optional number (bounds checked later)."""
    from pydantic import create_model

    fields: dict[str, Any] = {}
    for name, f in RiskPolicy.model_fields.items():
        typ = int if f.annotation is int else float
        fields[name] = (typ | None, None)
    return create_model("WireRisk", __base__=_Wire, **fields)  # type: ignore[call-overload]


WireRisk = _risk_wire_model()


class DirectiveWire(_Wire):
    stage: PhaseId
    objectives: list[WireObjective] = Field(default_factory=list)
    risk_policy: WireRisk | None = None  # type: ignore[valid-type]
    deadline_adjustments: list[WireDeadline] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    option_bias: list[WireBias] = Field(default_factory=list)
    lesson_notes: list[WireLessonNote] = Field(default_factory=list)
    rationale: str = ""


# --- JSON schema (hand-built, deterministic, structured-output compatible) ------------------------------


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _obj(properties: dict[str, Any], description: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
    if description:
        out["description"] = description
    return out


def _risk_schema() -> dict[str, Any]:
    props: dict[str, Any] = {}
    for name, (lo, hi) in RiskPolicy.bounds().items():
        f = RiskPolicy.model_fields[name]
        typ = "integer" if f.annotation is int else "number"
        default = f.default
        props[name] = {
            "anyOf": [{"type": typ}, {"type": "null"}],
            "description": f"null keeps the current value; allowed {lo:g} to {hi:g} (playbook default {default:g})",
        }
    return _obj(props, "New values for bounded risk settings; null fields are unchanged")


def directive_output_schema() -> dict[str, Any]:
    """The JSON schema the strategist's final answer must follow (stable across calls)."""
    return _obj(
        {
            "stage": {"type": "string", "enum": [p.value for p in PhaseId], "description": "the phase you believe is current"},
            "objectives": {
                "type": "array",
                "description": "at most 5, most important first",
                "items": _obj(
                    {
                        "kind": {"type": "string", "enum": list(OBJECTIVE_KINDS)},
                        "target": {"type": "string", "description": "milestone id, item id, skill name, area label or route id"},
                        "priority": {"type": "integer", "description": "0 (low) to 10 (high)"},
                        "params": {
                            "type": "array",
                            "items": _obj(
                                {
                                    "key": {"type": "string"},
                                    "value": {"anyOf": [{"type": "string"}, {"type": "number"}, {"type": "boolean"}]},
                                }
                            ),
                        },
                    }
                ),
            },
            "risk_policy": _nullable(_risk_schema()),
            "deadline_adjustments": {
                "type": "array",
                "description": "only deadlines with declared bounds; thresholds inside them",
                "items": _obj({"deadline_id": {"type": "string"}, "threshold": {"type": "number"}}),
            },
            "preferred_skills": {"type": "array", "description": "at most 8; offered skills only", "items": {"type": "string"}},
            "option_bias": {
                "type": "array",
                "description": "offered skills only; bias from -1 to 1",
                "items": _obj({"skill": {"type": "string"}, "bias": {"type": "number"}}),
            },
            "lesson_notes": {
                "type": "array",
                "description": "rarely used; each note cites event refs listed in TRIGGER",
                "items": _obj(
                    {
                        "kind": {"type": "string", "enum": list(NOTE_KINDS)},
                        "text": {"type": "string", "description": "at most 300 characters"},
                        "evidence_refs": {"type": "array", "items": {"type": "string"}},
                        "phase": _nullable({"type": "string", "enum": [p.value for p in PhaseId]}),
                    }
                ),
            },
            "rationale": {"type": "string", "description": "two or three sentences, under 800 characters"},
        }
    )


DIRECTIVE_OUTPUT_SCHEMA: dict[str, Any] = directive_output_schema()


# --- results ----------------------------------------------------------------------------------------------


class RejectReason(StrEnum):
    EMPTY = "empty"
    NOT_JSON = "not_json"
    SCHEMA = "schema"
    UNKNOWN_FIELD = "unknown_field"
    OUT_OF_BOUNDS = "out_of_bounds"
    FIXED_DEADLINE = "fixed_deadline"
    UNKNOWN_DEADLINE = "unknown_deadline"
    UNKNOWN_SKILL = "unknown_skill"
    UNKNOWN_TARGET = "unknown_target"

    @property
    def dropped_reason(self) -> str:
        """The ``DirectiveDropped.reason`` vocabulary: invalid | out_of_bounds | unknown_skill."""
        if self in (RejectReason.OUT_OF_BOUNDS, RejectReason.FIXED_DEADLINE):
            return "out_of_bounds"
        if self is RejectReason.UNKNOWN_SKILL:
            return "unknown_skill"
        return "invalid"


class DirectiveRejection(BaseModel):
    model_config = ConfigDict(frozen=True)

    reason: RejectReason
    detail: str


class LessonNote(BaseModel):
    """A model-proposed lesson candidate (written as a run-loop candidate, reviewed offline)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["observation", "procedure", "warning"]
    text: str
    evidence_refs: tuple[str, ...]
    phase: PhaseId | None = None


@dataclass(frozen=True)
class ParseContext:
    """What a directive is validated against; built by the context assembler for each call."""

    model_id: str
    stage_epoch: int
    offered_skills: frozenset[str]
    phase_table: PhaseTable | None = None
    known_routes: frozenset[str] | None = None
    evidence_refs: frozenset[str] = frozenset()
    issued_at: Stamp | None = None

    def with_model(self, model_id: str) -> "ParseContext":
        return dataclasses.replace(self, model_id=model_id)


@dataclass(frozen=True)
class ParseResult:
    directive: Directive | None
    rejection: DirectiveRejection | None = None
    lesson_notes: tuple[LessonNote, ...] = ()
    dropped_notes: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return self.directive is not None


class _Reject(Exception):
    def __init__(self, reason: RejectReason, detail: str) -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason.value}: {detail}")


def _errors_summary(exc: ValidationError, limit: int = 3) -> str:
    parts = []
    for e in exc.errors(include_url=False)[:limit]:
        loc = ".".join(str(x) for x in e.get("loc", ()))
        parts.append(f"{loc}: {e.get('msg')}")
    return "; ".join(parts)


def _classify(exc: ValidationError) -> RejectReason:
    types = {e.get("type") for e in exc.errors(include_url=False)}
    if "extra_forbidden" in types:
        return RejectReason.UNKNOWN_FIELD
    if types and types <= BOUND_ERROR_TYPES | {"value_error"} and types & BOUND_ERROR_TYPES:
        return RejectReason.OUT_OF_BOUNDS
    return RejectReason.SCHEMA


def _first_non_finite(obj: Any, path: str = "$") -> str | None:
    """JSON path of the first NaN / Infinity in a parsed JSON value, else None."""
    if isinstance(obj, float):
        return None if math.isfinite(obj) else path
    if isinstance(obj, dict):
        for k, v in obj.items():
            hit = _first_non_finite(v, f"{path}.{k}")
            if hit is not None:
                return hit
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hit = _first_non_finite(v, f"{path}[{i}]")
            if hit is not None:
                return hit
    return None


def _known_milestones(table: PhaseTable) -> frozenset[str]:
    return frozenset(m for p in table.phases for m in p.milestones)


def parse_directive(text: str | None, ctx: ParseContext) -> ParseResult:
    """Validate one model answer; see the module docstring for the rules."""
    try:
        directive, notes, dropped = _parse(text, ctx)
    except _Reject as r:
        return ParseResult(directive=None, rejection=DirectiveRejection(reason=r.reason, detail=r.detail[:500]))
    return ParseResult(directive=directive, lesson_notes=notes, dropped_notes=dropped)


def _parse(text: str | None, ctx: ParseContext) -> tuple[Directive, tuple[LessonNote, ...], tuple[str, ...]]:
    if text is None or not text.strip():
        raise _Reject(RejectReason.EMPTY, "no answer text")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _Reject(RejectReason.NOT_JSON, f"not JSON: {exc.msg} at char {exc.pos}") from exc
    if not isinstance(obj, dict):
        raise _Reject(RejectReason.SCHEMA, f"expected a JSON object, got {type(obj).__name__}")
    bad = _first_non_finite(obj)
    if bad is not None:
        raise _Reject(RejectReason.OUT_OF_BOUNDS, f"{bad} is not a finite number")
    try:
        wire = DirectiveWire.model_validate_json(text, strict=True)
    except ValidationError as exc:
        raise _Reject(_classify(exc), _errors_summary(exc)) from exc

    # risk policy (core bounds)
    risk: RiskPolicyUpdate | None = None
    if wire.risk_policy is not None:
        values = {k: v for k, v in wire.risk_policy.model_dump().items() if v is not None}
        if values:
            try:
                risk = RiskPolicyUpdate(**values)
            except ValidationError as exc:
                raise _Reject(_classify(exc), _errors_summary(exc)) from exc

    # option bias
    bias: dict[str, float] = {}
    for b in wire.option_bias:
        if b.skill in bias:
            raise _Reject(RejectReason.SCHEMA, f"option_bias lists {b.skill!r} twice")
        if not -1.0 <= b.bias <= 1.0:
            raise _Reject(RejectReason.OUT_OF_BOUNDS, f"option_bias[{b.skill!r}] = {b.bias} is outside [-1, 1]")
        bias[b.skill] = float(b.bias)

    # offered options only
    not_offered = sorted({*wire.preferred_skills, *bias} - ctx.offered_skills)
    if not_offered:
        raise _Reject(RejectReason.UNKNOWN_SKILL, f"not offered in this call: {', '.join(not_offered)}")
    if len(set(wire.preferred_skills)) != len(wire.preferred_skills):
        raise _Reject(RejectReason.SCHEMA, "preferred_skills lists a skill twice")

    # deadlines
    adjustments: list[DeadlineAdjustment] = []
    seen: set[str] = set()
    for d in wire.deadline_adjustments:
        if d.deadline_id in seen:
            raise _Reject(RejectReason.SCHEMA, f"deadline {d.deadline_id!r} adjusted twice")
        seen.add(d.deadline_id)
        if ctx.phase_table is None:
            raise _Reject(RejectReason.UNKNOWN_DEADLINE, f"deadline {d.deadline_id!r}: no phase table to validate against")
        try:
            spec = ctx.phase_table.deadline(d.deadline_id)
        except KeyError as exc:
            raise _Reject(RejectReason.UNKNOWN_DEADLINE, f"unknown deadline {d.deadline_id!r}") from exc
        if spec.bounds is None:
            raise _Reject(RejectReason.FIXED_DEADLINE, f"deadline {d.deadline_id!r} is fixed")
        lo, hi = spec.bounds
        if not lo <= d.threshold <= hi:
            raise _Reject(RejectReason.OUT_OF_BOUNDS, f"deadline {d.deadline_id!r} threshold {d.threshold:g} outside [{lo:g}, {hi:g}]")
        adjustments.append(DeadlineAdjustment(deadline_id=d.deadline_id, threshold=float(d.threshold)))

    # objectives
    milestones = _known_milestones(ctx.phase_table) if ctx.phase_table is not None else None
    objectives: list[ObjectiveSpec] = []
    for o in wire.objectives:
        if o.kind == "milestone" and milestones is None:
            raise _Reject(RejectReason.UNKNOWN_TARGET, f"milestone {o.target!r}: no phase table to validate against")
        if o.kind == "milestone" and milestones is not None and o.target not in milestones:
            raise _Reject(RejectReason.UNKNOWN_TARGET, f"unknown milestone {o.target!r}")
        if o.kind == "route" and ctx.known_routes is None:
            raise _Reject(RejectReason.UNKNOWN_TARGET, f"route {o.target!r}: no known routes to validate against")
        if o.kind == "route" and o.target not in ctx.known_routes:
            raise _Reject(RejectReason.UNKNOWN_TARGET, f"unknown route {o.target!r}")
        if o.kind == "skill" and not SKILL_NAME_RE.match(o.target):
            raise _Reject(RejectReason.UNKNOWN_TARGET, f"skill objective {o.target!r} is not a namespaced skill name")
        params: dict[str, Any] = {}
        for p in o.params:
            if p.key in params:
                raise _Reject(RejectReason.SCHEMA, f"objective {o.target!r} repeats param {p.key!r}")
            params[p.key] = p.value
        try:
            objectives.append(ObjectiveSpec(kind=o.kind, target=o.target, params=params, priority=o.priority))
        except ValidationError as exc:
            raise _Reject(_classify(exc), _errors_summary(exc)) from exc

    try:
        directive = Directive(
            model_id=ctx.model_id,
            based_on_stage_epoch=ctx.stage_epoch,
            stage=wire.stage.value,
            objectives=tuple(objectives),
            risk_policy=risk,
            deadline_adjustments=tuple(adjustments),
            preferred_skills=tuple(wire.preferred_skills),
            option_bias=bias,
            rationale=wire.rationale,
            issued_at=ctx.issued_at,
        )
    except ValidationError as exc:
        raise _Reject(_classify(exc), _errors_summary(exc)) from exc

    notes: list[LessonNote] = []
    dropped: list[str] = []
    for n in wire.lesson_notes:
        refs = tuple(dict.fromkeys(n.evidence_refs))
        if not n.text.strip():
            dropped.append("empty lesson note")
        elif len(n.text) > LESSON_NOTE_MAX_CHARS:
            dropped.append(f"lesson note over {LESSON_NOTE_MAX_CHARS} characters")
        elif not refs:
            dropped.append("lesson note cites no evidence")
        elif not set(refs) <= ctx.evidence_refs:
            dropped.append(f"lesson note cites refs not in this call: {sorted(set(refs) - ctx.evidence_refs)}")
        elif len(notes) >= MAX_LESSON_NOTES:
            dropped.append(f"more than {MAX_LESSON_NOTES} lesson notes")
        else:
            notes.append(LessonNote(kind=n.kind, text=n.text.strip(), evidence_refs=refs, phase=n.phase))
    return directive, tuple(notes), tuple(dropped)


def wire_from_directive(d: Directive, lesson_notes: tuple[LessonNote, ...] = ()) -> dict[str, Any]:
    """The wire JSON for a core directive (fixtures and round-trip tests)."""
    risk = None
    if d.risk_policy is not None:
        risk = {k: getattr(d.risk_policy, k) for k in RiskPolicy.model_fields}
    return {
        "stage": d.stage,
        "objectives": [
            {"kind": o.kind, "target": o.target, "priority": o.priority, "params": [{"key": k, "value": v} for k, v in o.params.items()]}
            for o in d.objectives
        ],
        "risk_policy": risk,
        "deadline_adjustments": [{"deadline_id": a.deadline_id, "threshold": a.threshold} for a in d.deadline_adjustments],
        "preferred_skills": list(d.preferred_skills),
        "option_bias": [{"skill": k, "bias": v} for k, v in d.option_bias.items()],
        "lesson_notes": [
            {"kind": n.kind, "text": n.text, "evidence_refs": list(n.evidence_refs), "phase": None if n.phase is None else n.phase.value}
            for n in lesson_notes
        ],
        "rationale": d.rationale,
    }


__all__ = [
    "DIRECTIVE_OUTPUT_SCHEMA",
    "DirectiveRejection",
    "DirectiveWire",
    "LessonNote",
    "ParseContext",
    "ParseResult",
    "RejectReason",
    "directive_output_schema",
    "parse_directive",
    "wire_from_directive",
]
