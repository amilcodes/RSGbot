"""Measurement records and verdicts of the validation world.

A **run** (:class:`ScenarioRun`) is what one execution of a scenario measured: its samples,
operator marks, the world it ran in and where the evidence lives. Its shape deliberately
mirrors the rsg-practice mod's ``rsg-practice/validation-result@1`` document (PROTOCOL.md
section 10), so a run produced by our RCON driver and one produced by the mod are evaluated by
the same Python code: :meth:`ScenarioRun.from_practice_result` converts the mod's file.

A **verdict** (:class:`ScenarioVerdict`) is the Python decision over one or more runs: per fact
id a :class:`FactVerdict` with ``validated`` / ``conflicting`` / ``inconclusive``. "The mod
measures; Python decides": the mod's ``measured_values`` and provisional ``verdict`` are kept
for reference only and never decide a fact.

Decision policy (docs/modules/validation.md):

* ``validated`` -- enough samples, a consistent measurement and the pass criterion met. The
  overlay carries the **measured** value in the fact's own units and shape, which then wins in
  ``FactBase.value()`` even where it contradicts the recorded value.
* ``conflicting`` -- enough samples, but the measurement is inconsistent or fails a safety
  criterion. The overlay flips the fact to conflicting, so gates keep using its conservative
  value.
* ``inconclusive`` -- not enough data, errors, or a missing capability. Nothing is written.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import FactValue, ValidationResult
from rsg.core.version import GAME_VERSION

RUN_SCHEMA = "rsg.validation/run@1"
PRACTICE_RESULT_SCHEMA = "rsg-practice/validation-result@1"

SampleOutcome = Literal["ok", "skipped", "error", "invalid"]
RunMode = Literal["automatic", "semi_automatic", "observe_only", "not_applicable"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_run_id(experiment: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"vr-{stamp}-{experiment}-{uuid.uuid4().hex[:6]}"


class Sample(BaseModel):
    """One measurement: the parameters it was taken under and what was measured."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    i: int = Field(ge=0)
    params: dict[str, Any] = Field(default_factory=dict)
    measured: dict[str, Any] = Field(default_factory=dict)
    outcome: SampleOutcome = "ok"
    server_tick: int | None = None
    wall_ms: int | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"

    def p(self, key: str, default: Any = None) -> Any:
        return self.params.get(key, default)

    def m(self, key: str, default: Any = None) -> Any:
        return self.measured.get(key, default)

    def matches(self, **params: Any) -> bool:
        return all(self.params.get(k) == v for k, v in params.items())


class Mark(BaseModel):
    """An operator annotation on a semi-automatic run (``validate.mark``)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    key: str
    value: Any = None
    server_tick: int | None = None


class WorldInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    seed: int | None = None
    difficulty: str | None = None
    level_name: str | None = None


class ScenarioRun(BaseModel):
    """Everything one execution of a validation scenario measured (``rsg.validation/run@1``)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_id: str = Field(default=RUN_SCHEMA, alias="schema")
    run_id: str
    experiment: str  # scenario module suffix, e.g. "v14_boat_fall"
    validation_id: str
    fact_ids: tuple[str, ...]
    driver: str
    mode: RunMode = "automatic"
    operator: str | None = None
    minecraft_version: str  # from a verified source (driver.game_version()); never defaulted
    version_source: str | None = None  # how the version was verified (server jar version.json, log line, mod document)
    world: WorldInfo = Field(default_factory=WorldInfo)
    params: dict[str, Any] = Field(default_factory=dict)
    started_at: str
    finished_at: str | None = None
    status: Literal["completed", "aborted", "error"] = "completed"
    samples: tuple[Sample, ...] = ()
    marks: tuple[Mark, ...] = ()
    summary: dict[str, Any] = Field(default_factory=dict)
    driver_measured_values: dict[str, Any] = Field(default_factory=dict)  # informational only
    driver_verdict: str | None = None  # informational only (the mod's provisional verdict)
    evidence_refs: tuple[str, ...] = ()
    notes: str | None = None

    # -- queries ------------------------------------------------------------------------------------------------
    def ok_samples(self, where: Callable[[Sample], bool] | None = None, **params: Any) -> list[Sample]:
        """Samples with outcome ``ok`` matching ``params`` (and the optional predicate)."""
        return [s for s in self.samples if s.ok and s.matches(**params) and (where is None or where(s))]

    def mark_values(self, key: str) -> list[Any]:
        return [m.value for m in self.marks if m.key == key]

    @property
    def date(self) -> str:
        return (self.finished_at or self.started_at)[:10]

    def to_json(self) -> str:
        return self.model_dump_json(by_alias=True, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "ScenarioRun":
        return cls.model_validate_json(text)

    @property
    def on_pinned_version(self) -> bool:
        """Whether the run was measured on the pinned game version (only such runs decide facts)."""
        return self.minecraft_version == GAME_VERSION

    @classmethod
    def load(cls, path: Path | str) -> "ScenarioRun":
        """Load a stored run (or an rsg-practice result); refuses runs of another game version."""
        p = Path(path)
        doc = json.loads(p.read_text(encoding="utf-8"))
        if doc.get("schema") == PRACTICE_RESULT_SCHEMA:
            return cls.from_practice_result(doc, path=p)
        run = cls.model_validate(doc)
        if not run.on_pinned_version:
            raise ValueError(f"{p}: run measured on Minecraft {run.minecraft_version}, not {GAME_VERSION}")
        return run

    # -- the rsg-practice mod's result document ------------------------------------------------------------------
    @classmethod
    def from_practice_result(cls, doc: Mapping[str, Any], *, path: Path | str | None = None) -> "ScenarioRun":
        """Convert ``rsg-practice/validation-result@1`` (PROTOCOL.md section 10) into a run.

        The mod's ``measured_values`` and ``verdict`` are carried as ``driver_*`` fields for
        reference; the samples are what Python evaluates.
        """
        if doc.get("schema") != PRACTICE_RESULT_SCHEMA:
            raise ValueError(f"not a {PRACTICE_RESULT_SCHEMA} document (schema={doc.get('schema')!r})")
        version = doc.get("minecraft_version")
        if version is None:
            raise ValueError("practice result does not state its minecraft_version; it cannot decide a 1.16.1 fact")
        if version != GAME_VERSION:
            raise ValueError(f"practice result is for Minecraft {version}, not {GAME_VERSION}")
        verdict = doc.get("verdict")
        status: Literal["completed", "aborted", "error"] = (
            "aborted" if verdict == "aborted" else "error" if verdict == "error" else "completed"
        )
        refs = [str(path)] if path is not None else []
        refs.append(str(doc["run_id"]))
        samples = [Sample.model_validate(s) for s in doc.get("samples", []) or []]
        marks = [Mark.model_validate(m) for m in doc.get("marks", []) or []]
        mode = doc.get("mode") or "automatic"
        return cls(
            run_id=str(doc["run_id"]),
            experiment=str(doc["experiment"]),
            validation_id=str(doc["validation_id"]),
            fact_ids=tuple(doc.get("fact_ids", []) or []),
            driver="rsg_practice",
            mode=mode,
            operator=doc.get("operator"),
            minecraft_version=str(version),
            version_source=f"rsg-practice result document (mod {doc.get('mod_version') or 'unknown'})",
            world=WorldInfo.model_validate(doc.get("world") or {}),
            params=dict(doc.get("params") or {}),
            started_at=str(doc.get("started_at") or utc_now_iso()),
            finished_at=doc.get("finished_at"),
            status=status,
            samples=tuple(samples),
            marks=tuple(marks),
            summary=dict(doc.get("summary") or {}),
            driver_measured_values=dict(doc.get("measured_values") or {}),
            driver_verdict=verdict,
            evidence_refs=tuple(refs),
            notes=doc.get("notes"),
        )


def samples_of(runs: Iterable[ScenarioRun], where: Callable[[Sample], bool] | None = None, **params: Any) -> list[Sample]:
    """``ok`` samples across ``runs`` (completed runs on the pinned game version only)."""
    out: list[Sample] = []
    for r in runs:
        if r.status != "completed" or not r.on_pinned_version:
            continue
        out.extend(r.ok_samples(where, **params))
    return out


def numbers(samples: Iterable[Sample], key: str, *alt_keys: str) -> list[float]:
    """Numeric ``measured[key]`` (or the first present alternative key) of each sample; skips missing."""
    out: list[float] = []
    for s in samples:
        for k in (key, *alt_keys):
            v = s.measured.get(k)
            if isinstance(v, bool):
                break
            if isinstance(v, (int, float)):
                out.append(float(v))
                break
    return out


# --- verdicts -----------------------------------------------------------------------------------------------------


class FactDecision(StrEnum):
    VALIDATED = "validated"
    CONFLICTING = "conflicting"
    INCONCLUSIVE = "inconclusive"

    @property
    def writes_overlay(self) -> bool:
        return self is not FactDecision.INCONCLUSIVE


class FactVerdict(BaseModel):
    """The Python decision for one fact id."""

    model_config = ConfigDict(frozen=True)

    fact_id: str
    validation_id: str
    decision: FactDecision
    measured_value: FactValue = None
    reason: str
    samples_used: int = 0
    sample_target: int | None = None
    agrees_with_recorded: bool | None = None  # measured value equals / supports the recorded value

    def to_overlay(self, *, scenario: str, evidence_refs: Iterable[str], date: str, extra_notes: str | None = None) -> ValidationResult:
        if not self.decision.writes_overlay:
            raise ValueError(f"{self.fact_id}: an inconclusive verdict writes no overlay")
        refs = tuple(dict.fromkeys(str(r) for r in evidence_refs if r))
        if not refs:
            raise ValueError(f"{self.fact_id}: an overlay needs at least one evidence reference")
        notes = self.reason if not extra_notes else f"{self.reason} | {extra_notes}"
        return ValidationResult(
            fact_id=self.fact_id,
            validation_id=self.validation_id,
            status=self.decision.value,  # type: ignore[arg-type]
            measured_value=self.measured_value,
            evidence_refs=refs,
            date=date,
            scenario=scenario,
            notes=notes,
        )


class ScenarioVerdict(BaseModel):
    """Decision over one or more runs of a scenario."""

    model_config = ConfigDict(frozen=True)

    validation_id: str
    scenario: str  # full scenario_ref, e.g. rsg.validation.scenarios.v03_projectile_damage
    run_ids: tuple[str, ...]
    facts: tuple[FactVerdict, ...]
    passed: bool | None  # pass criterion of validation_facts.yaml; None when not evaluable
    criterion: str
    details: dict[str, Any] = Field(default_factory=dict)
    calibration: dict[str, Any] | None = None  # per-machine calibration output (V09, V10)

    def fact(self, fact_id: str) -> FactVerdict:
        for f in self.facts:
            if f.fact_id == fact_id:
                return f
        raise KeyError(fact_id)

    @property
    def decisions(self) -> dict[str, str]:
        return {f.fact_id: f.decision.value for f in self.facts}

    def overlays(self, evidence_refs: Iterable[str], date: str) -> list[ValidationResult]:
        refs = list(evidence_refs)
        return [
            f.to_overlay(scenario=self.scenario, evidence_refs=refs, date=date)
            for f in self.facts
            if f.decision.writes_overlay
        ]
