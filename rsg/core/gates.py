"""Hard-safety gates and gated option sets (interfaces + catalog schema).

Hard safety rules are option-REMOVING gates in code, never prompt lines. The catalog
(rsg/core/data/gates.yaml) is frozen core data: each entry has an id, the rule, the
option tags / skill globs it removes, its exceptions, the predicate the gates module
implements, the facts it depends on (with their status), source URLs and its 1.16.1
status. rsg.gates implements every catalog entry (its tests assert full coverage) and
the option generator, which must call the gate registry before anything is offered to
the arbiter or strategist and must log every offered option set (OptionSetOffered).

When a gate depends on an untested or conflicting fact it uses the fact's conservative
value (FactBase.value) and reports ``used_conservative_fact=True``.
"""

import fnmatch
import uuid
from typing import Literal, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .directive import Directive
from .skill import SkillRegistry, SkillSpec
from .worldview import WorldView


class GateSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    rule: str
    removes_tags: tuple[str, ...] = ()
    removes_skills: tuple[str, ...] = ()  # glob patterns over skill names
    exceptions: tuple[str, ...] = ()  # skill names that stay allowed when the exception predicate holds
    exception_predicate: str | None = None  # implemented by rsg.gates; must be TRUE for exceptions to apply
    applies_in: tuple[str, ...] = ("any",)  # dimension ids or "any"
    predicate: str  # implemented by rsg.gates; TRUE -> gate active -> options removed
    fact_ids: tuple[str, ...] = ()
    source_urls: tuple[str, ...] = Field(min_length=1)
    status: Literal["cited", "recommendation", "conflicting", "untested"]
    conservative: str = ""
    encodes_rejections: tuple[str, ...] = ()  # rejected_claims ids this gate enforces

    @field_validator("id")
    @classmethod
    def _gid(cls, v: str) -> str:
        if not v.startswith("gate."):
            raise ValueError("gate ids start with 'gate.'")
        return v

    def targets(self, skill: SkillSpec) -> bool:
        """Would this gate (when active) remove ``skill``? Exceptions are handled by the gate."""
        if set(self.removes_tags) & set(skill.gate_tags):
            return True
        return any(fnmatch.fnmatchcase(skill.name, pat) for pat in self.removes_skills)


class GateDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    gate_id: str
    active: bool
    removed: tuple[str, ...] = ()
    reason: str = ""
    used_conservative_fact: bool = False
    fact_statuses: dict[str, str] = Field(default_factory=dict)


@runtime_checkable
class Gate(Protocol):
    spec: GateSpec

    def evaluate(self, view: WorldView, directive: Directive | None, candidates: Sequence[SkillSpec]) -> GateDecision: ...


class OfferedOption(BaseModel):
    model_config = ConfigDict(frozen=True)

    skill: str
    summary: str
    params: dict = Field(default_factory=dict)
    score: float | None = None
    tags: tuple[str, ...] = ()


class OptionSet(BaseModel):
    model_config = ConfigDict(frozen=True)

    option_set_id: str = Field(default_factory=lambda: "os-" + uuid.uuid4().hex[:12])
    view_seq: int
    stage_epoch: int
    phase: str | None
    offered: tuple[OfferedOption, ...]
    removed: tuple[tuple[str, str], ...] = ()  # (skill, gate_id)
    decisions: tuple[GateDecision, ...] = ()
    directive_id: str | None = None

    def offered_names(self) -> list[str]:
        return [o.skill for o in self.offered]

    def contains(self, skill: str) -> bool:
        return any(o.skill == skill for o in self.offered)


@runtime_checkable
class OptionGenerator(Protocol):
    """Candidate selection (phase + directive objectives + preconditions) -> gates -> OptionSet.

    Must publish OptionSetOffered for every set it returns.
    """

    def options(self, view: WorldView, directive: Directive | None, registry: SkillRegistry) -> OptionSet: ...
