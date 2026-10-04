"""Knowledge schemas: version-pinned facts, the phase table, phase cards, lessons,
validation facts, rejected claims and the calculator protocol.

Where knowledge lives (safe-completion report, "Put knowledge in gates and tables"):

    hard safety rules       -> gates (rsg.gates; catalog rsg/core/data/gates.yaml)
    deadlines and fallbacks -> supervisor milestone clock (rsg/core/data/phases.yaml)
    exact numbers           -> facts + calculators (this module; rsg.calculators)
    prerequisites/recipes   -> goal graph walked by code (rsg.knowledge)
    phase procedure         -> short phase cards (rsg.knowledge, data/cards/)
    priorities/judgment     -> short prose in the strategist protocol block
    lessons from runs       -> LessonStore entries with scope, evidence, expiry,
                               promoted offline only (this module)

Facts: every entry is pinned to 1.16.1 with a source URL and a status (cited,
calculated, validated, conflicting, untested, rejected). Numbers come from data files
and calculators, never from model recall. Gates that depend on an untested or
conflicting fact use its ``conservative_value`` (FactBase.value does this and reports
it). Validation results are overlays in data/validation_results/ written only by the
VALIDATION role; FactBase applies them at load time.

Licensing (docs/LICENSING.md): numbers may come from PrismarineJS minecraft-data (MIT),
misode mcmeta 1.16.1-data and the user's own client jar data; Minecraft Wiki prose is
CC BY-NC-SA with an anti-AI-training policy, so cite URLs and paraphrase in our own
words, never vendor its text; the Metacor guide has no licence (learn, do not copy);
Ninjabrain Bot is GPL (implement the Bayesian triangulation clean-room from the PDF).
"""

import json
import re
import uuid
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable, Literal, Protocol, runtime_checkable

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .directive import RiskPolicy
from .errors import FactLintError, FactNotFound, PrivilegedChannelForbidden
from .predicates import PredicateSpec
from .ruleset import CapabilityToken, Channel, verify_token
from .version import GAME_VERSION

CORE_DATA_DIR = Path(__file__).resolve().parent / "data"
ID_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")
URL_RE = re.compile(r"^https?://\S+$")

# --- facts ----------------------------------------------------------------------------------------------------------


class FactStatus(StrEnum):
    CITED = "cited"  # taken from a cited source, no conflict known
    CALCULATED = "calculated"  # computed by us from cited formulas / data (re-derivable, unit-tested)
    VALIDATED = "validated"  # confirmed in the 1.16.1 validation world (overlay)
    CONFLICTING = "conflicting"  # sources disagree; use conservative_value until validated
    UNTESTED = "untested"  # procedure or value with no test yet; use conservative_value
    REJECTED = "rejected"  # known-wrong / corrupted; may never be used (kept for lint)

    @property
    def needs_conservative(self) -> bool:
        return self in (FactStatus.CONFLICTING, FactStatus.UNTESTED)


FactValue = float | int | str | bool | list[Any] | dict[str, Any] | None


class Fact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    value: FactValue
    unit: str | None = None
    version: str
    changed_in: str | None = None  # first version where this changed (e.g. "1.16.2")
    changed_to: FactValue = None  # value from changed_in onward, when known
    source_url: str
    extra_sources: tuple[str, ...] = ()
    status: FactStatus
    candidates: tuple[FactValue, ...] = ()  # competing values for CONFLICTING facts
    conservative_value: FactValue = None
    safety_relevant: bool = False
    test_ref: str | None = None  # validation fact id (V01..V21) or test path
    notes: str | None = Field(default=None, max_length=600)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError(f"fact id {v!r} must be namespaced lower_snake (a.b)")
        return v

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != GAME_VERSION:
            raise ValueError(f"fact version must be {GAME_VERSION!r}, got {v!r}")
        return v

    @field_validator("source_url")
    @classmethod
    def _source(cls, v: str) -> str:
        if not v or not URL_RE.match(v):
            raise ValueError("every fact needs an http(s) source_url")
        return v

    @model_validator(mode="after")
    def _status_rules(self) -> "Fact":
        if self.status is FactStatus.CONFLICTING and len(self.candidates) < 2:
            raise ValueError(f"{self.id}: a conflicting fact lists at least two candidates")
        if self.status.needs_conservative and self.safety_relevant and self.conservative_value is None:
            raise ValueError(f"{self.id}: an untested/conflicting safety-relevant fact needs conservative_value")
        if self.status is FactStatus.REJECTED and not self.notes:
            raise ValueError(f"{self.id}: a rejected fact must say why in notes")
        return self


class FactLookup(BaseModel):
    model_config = ConfigDict(frozen=True)

    fact_id: str
    value: FactValue
    status: FactStatus
    used_conservative: bool


class ValidationResult(BaseModel):
    """Overlay written by the VALIDATION role (rsg.validation) into data/validation_results/."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact_id: str
    validation_id: str  # V01..V21 or a set-piece / drill id
    status: Literal["validated", "conflicting"]
    measured_value: FactValue = None
    evidence_refs: tuple[str, ...] = Field(min_length=1)
    date: str
    scenario: str
    notes: str | None = None


def lint_fact_dict(d: dict[str, Any]) -> list[str]:
    try:
        Fact.model_validate(d)
        return []
    except ValidationError as exc:
        fid = d.get("id", "<no id>")
        return [f"{fid}: {e['loc']}: {e['msg']}" if e.get("loc") else f"{fid}: {e['msg']}" for e in exc.errors()]


def _read_yaml(path: Path) -> Any:
    with Path(path).open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


class FactBase:
    """Read-only at run time. Writers: data importer (offline) and validation overlays."""

    def __init__(self, facts: Iterable[Fact], overlays: Iterable[ValidationResult] = ()) -> None:
        self._facts: dict[str, Fact] = {}
        problems: list[str] = []
        for f in facts:
            if f.id in self._facts:
                problems.append(f"duplicate fact id {f.id}")
            self._facts[f.id] = f
        self._overlays: dict[str, ValidationResult] = {}
        for o in overlays:
            if o.fact_id not in self._facts:
                problems.append(f"validation result for unknown fact {o.fact_id}")
                continue
            self._overlays[o.fact_id] = o
        if problems:
            raise FactLintError(problems)

    # -- loading ---------------------------------------------------------------------------------------
    @classmethod
    def load(cls, paths: Iterable[Path | str], overlay_paths: Iterable[Path | str] = ()) -> "FactBase":
        facts: list[Fact] = []
        problems: list[str] = []
        for p in paths:
            p = Path(p)
            files = sorted(p.glob("*.yaml")) if p.is_dir() else [p]
            for f in files:
                doc = _read_yaml(f) or {}
                if doc.get("version") != GAME_VERSION:
                    problems.append(f"{f.name}: file version must be {GAME_VERSION!r}")
                for raw in doc.get("facts", []):
                    errs = lint_fact_dict(raw)
                    if errs:
                        problems.extend(f"{f.name}: {e}" for e in errs)
                    else:
                        facts.append(Fact.model_validate(raw))
        overlays: list[ValidationResult] = []
        for p in overlay_paths:
            p = Path(p)
            files = sorted(p.glob("*.yaml")) if p.is_dir() else ([p] if p.exists() else [])
            for f in files:
                doc = _read_yaml(f) or {}
                for raw in doc.get("results", []):
                    try:
                        overlays.append(ValidationResult.model_validate(raw))
                    except ValidationError as exc:
                        problems.append(f"{f.name}: {exc.errors()[0]['msg']}")
        if problems:
            raise FactLintError(problems)
        return cls(facts, overlays)

    @classmethod
    def load_core(cls, extra_paths: Iterable[Path | str] = (), overlay_paths: Iterable[Path | str] = ()) -> "FactBase":
        return cls.load([CORE_DATA_DIR / "facts_core.yaml", *extra_paths], overlay_paths)

    # -- queries ----------------------------------------------------------------------------------------
    def ids(self) -> list[str]:
        return sorted(self._facts)

    def __contains__(self, fact_id: str) -> bool:
        return fact_id in self._facts

    def get(self, fact_id: str) -> Fact:
        try:
            return self._facts[fact_id]
        except KeyError as exc:
            raise FactNotFound(fact_id) from exc

    def effective_status(self, fact_id: str) -> FactStatus:
        o = self._overlays.get(fact_id)
        if o is not None:
            return FactStatus(o.status)
        return self.get(fact_id).status

    def value(self, fact_id: str) -> FactLookup:
        """Value to USE: validated overlay > conservative value (untested/conflicting) > value."""
        f = self.get(fact_id)
        status = self.effective_status(fact_id)
        if status is FactStatus.REJECTED:
            raise FactNotFound(f"{fact_id} is a rejected fact and may not be used")
        o = self._overlays.get(fact_id)
        if o is not None and status is FactStatus.VALIDATED and o.measured_value is not None:
            return FactLookup(fact_id=fact_id, value=o.measured_value, status=status, used_conservative=False)
        if status.needs_conservative and f.conservative_value is not None:
            return FactLookup(fact_id=fact_id, value=f.conservative_value, status=status, used_conservative=True)
        return FactLookup(fact_id=fact_id, value=f.value, status=status, used_conservative=False)

    def num(self, fact_id: str) -> float:
        v = self.value(fact_id).value
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id} is not numeric")
        return float(v)

    def by_prefix(self, prefix: str) -> list[Fact]:
        return [f for k, f in sorted(self._facts.items()) if k.startswith(prefix)]


# --- phases, deadlines, fallbacks --------------------------------------------------------------------------------------


class PhaseId(StrEnum):
    OVERWORLD_KIT = "overworld_kit"
    PORTAL = "portal"
    NETHER_SEARCH = "nether_search"
    PEARLS = "pearls"
    FORTRESS = "fortress"
    EXIT_LOCATE = "exit_locate"
    STRONGHOLD = "stronghold"
    END_ARRIVAL = "end_arrival"
    DRAGON = "dragon"


class ExitGateItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    item: str  # canonical item id, or "tag:<name>" (e.g. tag:beds, tag:boats)
    min: int = Field(ge=1)
    min_if_following_eyes: int | None = None
    any_of: tuple[str, ...] = ()  # alternatives that also satisfy the requirement
    variant: str | None = None
    worn: bool = False  # must be equipped (e.g. gold boots)


class ExitGate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    items: tuple[ExitGateItem, ...] = ()
    food_points_min: int | None = None
    conditions: tuple[PredicateSpec, ...] = ()


class DeadlineKind(StrEnum):
    IGT_MINUTES = "igt_minutes"  # absolute run IGT
    PHASE_MINUTES = "phase_minutes"  # IGT minutes since the phase started
    ROUTE_MINUTES = "route_minutes"  # IGT minutes since the named sub-route started
    DAY_TIME_TICK = "day_time_tick"  # estimated world day time
    CONDITION = "condition"  # fires when the condition predicate holds


class DeadlineSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    phase: PhaseId
    kind: DeadlineKind
    threshold: float | None = None
    route: str | None = None  # for ROUTE_MINUTES
    condition: PredicateSpec | None = None  # extra condition (all kinds) / trigger (CONDITION)
    bounds: tuple[float, float] | None = None  # strategist-tunable range; None = fixed
    fallback: str
    text: str
    source_url: str
    status: Literal["cited", "recommendation", "conflicting", "untested"]
    fact_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> "DeadlineSpec":
        if self.kind is DeadlineKind.CONDITION:
            if self.condition is None:
                raise ValueError(f"{self.id}: a CONDITION deadline needs a condition")
        elif self.threshold is None:
            raise ValueError(f"{self.id}: a timed deadline needs a threshold")
        if self.kind is DeadlineKind.ROUTE_MINUTES and not self.route:
            raise ValueError(f"{self.id}: ROUTE_MINUTES needs a route")
        if self.bounds is not None:
            lo, hi = self.bounds
            if self.threshold is None or not (lo <= self.threshold <= hi):
                raise ValueError(f"{self.id}: threshold must lie inside its bounds")
        return self

    def validate_adjustment(self, threshold: float) -> float:
        if self.bounds is None:
            raise ValueError(f"deadline {self.id} is fixed; it cannot be adjusted")
        lo, hi = self.bounds
        if not lo <= threshold <= hi:
            raise ValueError(f"deadline {self.id} threshold {threshold} outside bounds {self.bounds}")
        return threshold


class FallbackKind(StrEnum):
    SKILL = "skill"  # run a scripted skill
    ROUTE_SWITCH = "route_switch"  # switch the phase sub-route
    REPLAN = "replan"  # force a strategist call
    PHASE_RESTART = "phase_restart"


class FallbackSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    kind: FallbackKind
    target: str  # skill name, route id or phase id
    params: dict[str, Any] = Field(default_factory=dict)
    text: str


class AntiStallSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    replan_after_expiries: int = 1
    scripted_fallback_after_expiries: int = 2
    abort_after_expiries: int = 3
    loop_same_call_failures: int = 3
    position_window_s: float = 60.0
    min_displacement_blocks: float = 4.0


class PhaseSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: PhaseId
    order: int
    title: str
    exit_gate: ExitGate
    budget_minutes: dict[str, tuple[float, float]]  # "total" plus named sub-budgets
    deadlines: tuple[DeadlineSpec, ...]
    stall_seconds: float = Field(gt=0)  # no ledger progress within this IGT window -> forced re-plan
    death_prior_key: str  # key into benchmarks.yaml death prior
    milestones: tuple[str, ...]  # milestone ids credited in this phase


class PhaseTable(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    authority: str
    source: str
    total_budget_minutes: tuple[float, float]
    anti_stall: AntiStallSpec
    phases: tuple[PhaseSpec, ...]
    fallbacks: tuple[FallbackSpec, ...]

    @model_validator(mode="after")
    def _check(self) -> "PhaseTable":
        if self.version != GAME_VERSION:
            raise ValueError("phase table must be pinned to 1.16.1")
        ids = [p.id for p in self.phases]
        if ids != list(PhaseId):
            raise ValueError("phases must list all nine PhaseIds in order")
        fb = {f.id for f in self.fallbacks}
        for p in self.phases:
            for d in p.deadlines:
                if d.fallback not in fb:
                    raise ValueError(f"deadline {d.id} references unknown fallback {d.fallback}")
                if d.phase is not p.id:
                    raise ValueError(f"deadline {d.id} is listed under the wrong phase")
        return self

    def phase(self, pid: PhaseId | str) -> PhaseSpec:
        pid = PhaseId(pid)
        return next(p for p in self.phases if p.id is pid)

    def deadline(self, deadline_id: str) -> DeadlineSpec:
        for p in self.phases:
            for d in p.deadlines:
                if d.id == deadline_id:
                    return d
        raise KeyError(deadline_id)

    def fallback(self, fallback_id: str) -> FallbackSpec:
        return next(f for f in self.fallbacks if f.id == fallback_id)

    def condition_predicate_names(self) -> set[str]:
        names: set[str] = set()
        for p in self.phases:
            names |= {c.name for c in p.exit_gate.conditions}
            names |= {d.condition.name for d in p.deadlines if d.condition is not None}
        return names


def load_phase_table(path: Path | str | None = None) -> PhaseTable:
    return PhaseTable.model_validate(_read_yaml(Path(path) if path else CORE_DATA_DIR / "phases.yaml"))


# --- phase cards --------------------------------------------------------------------------------------------------------

PHASE_CARD_MAX_TOKENS = 1200


def estimate_tokens(text: str) -> int:
    """Conservative heuristic (~3.5 chars per token). The strategist may use an exact counter."""
    return max(1, int(len(text) / 3.5) + 1)


class PhaseCard(BaseModel):
    """Short flowchart card for the planner (~ a few hundred tokens). Authored in data/cards/."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    phase_id: PhaseId
    title: str
    entry: str
    steps: tuple[str, ...]
    exit: str
    fallbacks: tuple[str, ...] = ()
    allowed_skills: tuple[str, ...] = ()
    deadline_ids: tuple[str, ...] = ()
    version: str = GAME_VERSION

    def render(self) -> str:
        lines = [f"PHASE {self.phase_id.value}: {self.title}", f"ENTRY: {self.entry}", "STEPS:"]
        lines += [f"  {i + 1}. {s}" for i, s in enumerate(self.steps)]
        lines.append(f"EXIT: {self.exit}")
        if self.fallbacks:
            lines.append("FALLBACKS:")
            lines += [f"  - {f}" for f in self.fallbacks]
        return "\n".join(lines)

    @model_validator(mode="after")
    def _budget(self) -> "PhaseCard":
        if self.version != GAME_VERSION:
            raise ValueError("phase cards are pinned to 1.16.1")
        if estimate_tokens(self.render()) > PHASE_CARD_MAX_TOKENS:
            raise ValueError(f"phase card {self.phase_id.value} exceeds {PHASE_CARD_MAX_TOKENS} tokens")
        return self


# --- lessons ----------------------------------------------------------------------------------------------------------------


class LessonStatus(StrEnum):
    CANDIDATE = "candidate"  # written by the run loop; never retrieved; expires at run end
    CONFIRMED = "confirmed"  # an offline reviewer accepted it with evidence
    PROMOTED = "promoted"  # turned into a gate/test after >= 2 confirming episodes or a scripted test
    EXPIRED = "expired"
    REJECTED = "rejected"


class LessonScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    phases: tuple[PhaseId, ...] = ()
    dimensions: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    note: str = Field(default="", max_length=200)

    def matches(self, phase: str | None, dimension: str | None = None, skill: str | None = None) -> bool:
        if self.phases and (phase is None or PhaseId(phase) not in self.phases):
            return False
        if self.dimensions and (dimension is None or dimension not in self.dimensions):
            return False
        if self.skills and (skill is None or skill not in self.skills):
            return False
        return True


class Lesson(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    kind: Literal["observation", "procedure", "warning", "risk_setting"]
    text: str = Field(max_length=300)
    scope: LessonScope
    evidence_refs: tuple[str, ...] = Field(min_length=1)
    created_run: str
    created_run_index: int | None = None
    created_by: Literal["run_loop", "offline_reviewer", "human"]
    reviewed_by: Literal["offline_reviewer", "human"] | None = None
    status: LessonStatus
    confirmations: int = Field(default=0, ge=0)
    single_loss: bool = False
    expires_after_runs: int | None = None  # relative to last_renewed_run_index
    last_renewed_run_index: int | None = None
    expires_at_run_end: bool = False
    risk_field: str | None = None  # for kind == risk_setting: a RiskPolicy field (bounded number, never a ban)
    risk_value: float | None = None
    promoted_gate_id: str | None = None
    scripted_test_ref: str | None = None

    @model_validator(mode="after")
    def _rules(self) -> "Lesson":
        if self.created_by == "run_loop" and self.reviewed_by is None:
            if self.status is not LessonStatus.CANDIDATE or not self.expires_at_run_end:
                raise ValueError("the run loop may only write CANDIDATE lessons that expire at run end")
        if self.status is not LessonStatus.CANDIDATE and self.created_by == "run_loop" and self.reviewed_by is None:
            raise ValueError("only an offline review can move a run-loop lesson out of CANDIDATE")
        if self.status is LessonStatus.PROMOTED:
            if not (self.confirmations >= 2 or self.scripted_test_ref):
                raise ValueError("promotion needs >= 2 confirming episodes or a scripted test")
            if not self.promoted_gate_id:
                raise ValueError("a promoted lesson names the gate/test it became")
        if self.single_loss and self.expires_after_runs is None:
            raise ValueError("single-loss lessons must carry an expiry")
        if self.kind == "risk_setting":
            bounds = RiskPolicy.bounds()
            if self.risk_field not in bounds or self.risk_value is None:
                raise ValueError("a risk_setting lesson names a RiskPolicy field and a value")
            lo, hi = bounds[self.risk_field]
            if (lo is not None and self.risk_value < lo) or (hi is not None and self.risk_value > hi):
                raise ValueError("a risk_setting lesson must stay within the core bounds (no bans)")
        return self

    def expired(self, current_run_index: int | None) -> bool:
        if self.status in (LessonStatus.EXPIRED, LessonStatus.REJECTED, LessonStatus.CANDIDATE):
            return True
        if self.expires_after_runs is None or current_run_index is None:
            return False
        base = self.last_renewed_run_index if self.last_renewed_run_index is not None else self.created_run_index
        return base is not None and current_run_index - base > self.expires_after_runs


class LessonStore:
    """File-backed lesson store. Run loop: write candidates only. Offline reviewer: confirm/promote/expire.

    Construct with capability tokens: ``LESSONS_READ`` to retrieve, ``LESSON_CANDIDATE_WRITE``
    to write candidates (agent), ``LESSON_PROMOTE`` to confirm/promote/expire (REVIEWER role,
    OFFLINE_SIM mode only).
    """

    MAX_RETRIEVED = 3

    def __init__(self, root: Path | str, *tokens: CapabilityToken) -> None:
        self.root = Path(root)
        self._tokens = {t.channel: t for t in tokens if isinstance(t, CapabilityToken)}

    def _need(self, channel: Channel) -> None:
        t = self._tokens.get(channel)
        if t is None:
            raise PrivilegedChannelForbidden(f"LessonStore operation needs a {channel.value!r} token")
        verify_token(t, channel)

    def _path(self, lesson_id: str) -> Path:
        return self.root / f"{lesson_id}.json"

    def _save(self, lesson: Lesson) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._path(lesson.id).write_text(lesson.model_dump_json(indent=2), encoding="utf-8")

    def all(self) -> list[Lesson]:
        if not self.root.exists():
            return []
        return [Lesson.model_validate_json(p.read_text(encoding="utf-8")) for p in sorted(self.root.glob("*.json"))]

    def get(self, lesson_id: str) -> Lesson:
        return Lesson.model_validate_json(self._path(lesson_id).read_text(encoding="utf-8"))

    # -- run loop ------------------------------------------------------------------------------
    def write_candidate(
        self,
        *,
        text: str,
        kind: Literal["observation", "procedure", "warning", "risk_setting"],
        scope: LessonScope,
        evidence_refs: Iterable[str],
        run_id: str,
        run_index: int | None = None,
        risk_field: str | None = None,
        risk_value: float | None = None,
    ) -> Lesson:
        self._need(Channel.LESSON_CANDIDATE_WRITE)
        lesson = Lesson(
            id="L-" + uuid.uuid4().hex[:12],
            kind=kind,
            text=text,
            scope=scope,
            evidence_refs=tuple(evidence_refs),
            created_run=run_id,
            created_run_index=run_index,
            created_by="run_loop",
            status=LessonStatus.CANDIDATE,
            expires_at_run_end=True,
            risk_field=risk_field,
            risk_value=risk_value,
        )
        self._save(lesson)
        return lesson

    def retrieve(
        self, phase: str | None, *, dimension: str | None = None, skill: str | None = None, run_index: int | None = None
    ) -> list[Lesson]:
        """At most MAX_RETRIEVED confirmed/promoted, unexpired lessons in scope. Never candidates."""
        self._need(Channel.LESSONS_READ)
        out = [
            l
            for l in self.all()
            if l.status in (LessonStatus.CONFIRMED, LessonStatus.PROMOTED)
            and not l.expired(run_index)
            and l.scope.matches(phase, dimension, skill)
        ]
        out.sort(key=lambda l: (l.status is not LessonStatus.PROMOTED, -l.confirmations))
        return out[: self.MAX_RETRIEVED]

    # -- offline reviewer -------------------------------------------------------------------------
    def confirm(self, lesson_id: str, evidence_ref: str, *, run_index: int | None = None, single_loss: bool | None = None) -> Lesson:
        self._need(Channel.LESSON_PROMOTE)
        l = self.get(lesson_id)
        upd: dict[str, Any] = {
            "status": LessonStatus.CONFIRMED if l.status is not LessonStatus.PROMOTED else l.status,
            "confirmations": l.confirmations + 1,
            "evidence_refs": (*l.evidence_refs, evidence_ref),
            "reviewed_by": "offline_reviewer",
            "expires_at_run_end": False,
            "last_renewed_run_index": run_index,
        }
        if single_loss is not None:
            upd["single_loss"] = single_loss
            if single_loss and l.expires_after_runs is None:
                upd["expires_after_runs"] = 1
        new = Lesson.model_validate({**l.model_dump(), **upd})
        self._save(new)
        return new

    def promote(self, lesson_id: str, gate_id: str, *, scripted_test_ref: str | None = None) -> Lesson:
        self._need(Channel.LESSON_PROMOTE)
        l = self.get(lesson_id)
        new = Lesson.model_validate(
            {
                **l.model_dump(),
                "status": LessonStatus.PROMOTED,
                "reviewed_by": "offline_reviewer",
                "promoted_gate_id": gate_id,
                "scripted_test_ref": scripted_test_ref or l.scripted_test_ref,
            }
        )
        self._save(new)
        return new

    def expire(self, lesson_id: str) -> Lesson:
        self._need(Channel.LESSON_PROMOTE)
        l = self.get(lesson_id)
        new = Lesson.model_validate({**l.model_dump(), "status": LessonStatus.EXPIRED, "reviewed_by": "offline_reviewer"})
        self._save(new)
        return new


# --- validation facts and rejected claims -------------------------------------------------------------------------------


class ValidationTestSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    setup: str
    procedure: str
    measured: str
    pass_criterion: str
    sample_size: str


class ValidationFactSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # V01 .. V21
    title: str
    finding: str
    why: str
    test: ValidationTestSpec
    fact_ids: tuple[str, ...] = Field(min_length=1)
    status: Literal["conflicting", "untested"]
    sources: tuple[str, ...] = Field(min_length=1)
    conservative_branch: str
    scenario_ref: str  # module path in rsg.validation that implements it

    @field_validator("id")
    @classmethod
    def _vid(cls, v: str) -> str:
        if not re.fullmatch(r"V\d{2}", v):
            raise ValueError("validation fact ids are V01..V21")
        return v


def load_validation_facts(path: Path | str | None = None) -> list[ValidationFactSpec]:
    doc = _read_yaml(Path(path) if path else CORE_DATA_DIR / "validation_facts.yaml")
    if doc.get("version") != GAME_VERSION:
        raise FactLintError(["validation_facts.yaml must be pinned to 1.16.1"])
    return [ValidationFactSpec.model_validate(v) for v in doc["validation_facts"]]


class RejectedClaimKind(StrEnum):
    GUIDE_ERROR = "guide_error"  # a community statement contradicted by better sources
    CORRUPTED_VALUE = "corrupted_value"  # a number corrupted in transmission (e.g. LLM fetch)
    SUPERSEDED_DESIGN = "superseded_design"  # design-report item replaced by the safe-completion playbook


class RejectedClaim(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    kind: RejectedClaimKind
    claim: str
    appears_in: str
    correction: str
    authority: str
    corrected_fact_ids: tuple[str, ...] = ()
    lint_patterns: tuple[str, ...] = ()  # regexes that must not match phase cards / prompts

    @field_validator("lint_patterns")
    @classmethod
    def _compile(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for p in v:
            re.compile(p)
        return v


def load_rejected_claims(path: Path | str | None = None) -> list[RejectedClaim]:
    doc = _read_yaml(Path(path) if path else CORE_DATA_DIR / "rejected_claims.yaml")
    return [RejectedClaim.model_validate(c) for c in doc["rejected_claims"]]


def lint_text_against_rejected_claims(text: str, claims: Iterable[RejectedClaim] | None = None) -> list[str]:
    """Return ids of rejected claims whose patterns match ``text`` (phase cards, prompts)."""
    hits = []
    for c in claims if claims is not None else load_rejected_claims():
        for p in c.lint_patterns:
            if re.search(p, text):
                hits.append(c.id)
                break
    return hits


# --- calculators ------------------------------------------------------------------------------------------------------------


class CalcResult(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    value: Any
    fact_ids_used: tuple[str, ...]
    method: Literal["closed_form", "monte_carlo", "lookup", "bayesian"]
    samples: int | None = None
    seed: int | None = None
    notes: str = ""


@runtime_checkable
class Calculator(Protocol):
    """Pure function over the fact base (rsg.calculators). Exposed to the strategist as a tool."""

    name: str
    description: str

    def __call__(self, facts: FactBase, **kwargs: Any) -> CalcResult: ...


def dump_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)
