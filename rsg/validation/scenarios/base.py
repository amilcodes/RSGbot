"""The base class of the 21 fact scenarios.

A :class:`FactScenario` binds one row of ``validation_facts.yaml`` (its ``scenario_ref`` is
the module the subclass lives in) to

* a **procedure** -- the Python steps our RCON + bridge driver runs through a
  :class:`~rsg.validation.lab.Lab`, appending :class:`~rsg.validation.results.Sample` s whose
  ``params``/``measured`` keys match the rsg-practice experiment of the same name, and
* an **evaluation** -- the pass criterion of the row applied to one or more runs, producing a
  :class:`~rsg.validation.results.ScenarioVerdict` with a decision per fact id.

:meth:`FactScenario.run` prefers the driver's in-game experiment when the driver has one
(``driver.supports_experiment``), otherwise it checks the procedure's required capabilities and
the world's game version (``driver.game_version()``; ``GameVersionUnverified`` when it cannot be
verified or is not 1.16.1) and runs the procedure. Measurements always come from the world; a
missing capability raises ``DriverCapabilityMissing``. Only runs on the pinned version are
evaluated (:meth:`FactScenario.own_runs`).

A measurement that contradicts a fact goes through :meth:`FactScenario.refute`: with a
conservative branch the fact becomes ``conflicting`` (gates use the conservative value); a fact
without one becomes ``validated`` with the measured worst case when there is a safe number to
use, and stays ``inconclusive`` otherwise, so a refuted value is never left in force by a
``conflicting`` overlay (``FactBase.value`` falls back to the recorded value there).

Numbers that are game facts (recorded values, candidates, conservative values, time boxes)
are read from the :class:`~rsg.core.knowledge.FactBase` at evaluation time. Numbers in
``default_params`` are experiment parameters (distances, repeats, heights), overridable per run.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, ClassVar, Iterable, Mapping, Sequence

from rsg.core.knowledge import Fact, FactBase, FactValue
from rsg.core.version import GAME_VERSION

from ..driver import DriverCapability, ValidationDriver
from ..errors import CommandFailed, DriverCapabilityMissing, GameVersionUnverified, RconError, ReplyParseError, ScenarioAborted
from ..evidence import RunEvidence
from ..lab import Lab
from ..results import FactDecision, FactVerdict, Mark, RunMode, Sample, ScenarioRun, ScenarioVerdict, WorldInfo, new_run_id, utc_now_iso
from ..spec import ValidationCatalog, experiment_name, parse_sample_target


@dataclass
class ScenarioContext:
    """Mutable state of one procedure run."""

    lab: Lab
    params: dict[str, Any]
    run_id: str
    operator: str | None = None
    facts: FactBase | None = None
    subject: Any | None = None  # rsg.validation.trials.SubjectAgent for agent-performed scenarios (V01, V06, V12)
    samples: list[Sample] = field(default_factory=list)
    marks: list[Mark] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    evidence_refs: list[str] = field(default_factory=list)

    @property
    def driver(self) -> ValidationDriver:
        return self.lab.driver

    def p(self, key: str) -> Any:
        if key not in self.params:
            raise KeyError(f"scenario parameter {key!r} is not set")
        return self.params[key]

    def require_subject(self, scenario: str, skills: str) -> Any:
        if self.subject is None:
            from rsg.core.errors import NotConfigured

            raise NotConfigured(
                f"validation.{scenario}",
                f"this scenario is performed by the agent ({skills}): pass a SubjectAgent (rsg.validation.trials.SkillSubject) to the harness",
                doc="docs/modules/validation.md#set-pieces",
            )
        return self.subject

    def require_facts(self) -> FactBase:
        if self.facts is None:
            raise KeyError("this scenario needs the fact base (pass facts= to run)")
        return self.facts

    def fact_num(self, fact_id: str) -> float:
        """A game number: the FactBase entry, else the M08 body's declared proposed default."""
        from rsg.bodies.state.constants import fact_num  # lazy: pulls in the privileged body package

        return fact_num(self.facts, fact_id)

    def fact_value(self, fact_id: str) -> FactValue:
        if self.facts is None or fact_id not in self.facts:
            raise KeyError(f"fact {fact_id!r} is not available to this run")
        return self.facts.value(fact_id).value

    def sample(self, params: Mapping[str, Any], measured: Mapping[str, Any], outcome: str = "ok") -> Sample:
        s = Sample(i=len(self.samples), params=dict(params), measured=dict(measured), outcome=outcome)  # type: ignore[arg-type]
        self.samples.append(s)
        self.lab.log("sample", **s.model_dump(mode="json"))
        return s

    def mark(self, key: str, value: Any = None) -> None:
        self.marks.append(Mark(key=key, value=value))
        self.lab.log("mark", key=key, value=value)

    def note(self, text: str) -> None:
        self.notes.append(text)
        self.lab.log("note", text=text)


class FactScenario(abc.ABC):
    """One validation fact (V01..V21): procedure plus pass criterion."""

    validation_id: ClassVar[str]
    mode: ClassVar[RunMode] = "automatic"
    requires: ClassVar[frozenset[DriverCapability]] = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE})
    default_params: ClassVar[Mapping[str, Any]] = {}
    sample_target: ClassVar[int | None] = None
    default_runs: ClassVar[int] = 1  # runs (worlds) the harness performs by default; V08 needs 5
    procedure_summary: ClassVar[str] = ""

    def __init__(self, catalog: ValidationCatalog | None = None) -> None:
        self.catalog = catalog or ValidationCatalog.load()
        self.spec = self.catalog.get(self.validation_id)
        declared = parse_sample_target(self.spec.test.sample_size).count
        if declared is not None and self.sample_target != declared:
            raise ValueError(f"{self.validation_id}: sample_target {self.sample_target} != validation_facts.yaml {declared}")

    # -- identity ---------------------------------------------------------------------------------------------
    @property
    def experiment(self) -> str:
        return experiment_name(self.spec)

    @property
    def scenario_ref(self) -> str:
        return self.spec.scenario_ref

    @property
    def fact_ids(self) -> tuple[str, ...]:
        return self.spec.fact_ids

    def params(self, overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return {**dict(self.default_params), **dict(overrides or {})}

    def plan(self, overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """What this scenario measures and how (``python -m rsg.validation plan V03``)."""
        return {
            "validation_id": self.validation_id,
            "title": self.spec.title,
            "scenario": self.scenario_ref,
            "experiment": self.experiment,
            "fact_ids": list(self.fact_ids),
            "mode": self.mode,
            "requires": sorted(c.value for c in self.requires),
            "params": self.params(overrides),
            "sample_target": self.sample_target,
            "sample_size": self.spec.test.sample_size,
            "setup": self.spec.test.setup,
            "procedure": self.spec.test.procedure,
            "our_procedure": self.procedure_summary,
            "pass_criterion": self.spec.test.pass_criterion,
            "conservative_branch": self.spec.conservative_branch,
        }

    # -- running ----------------------------------------------------------------------------------------------
    async def run(
        self,
        driver: ValidationDriver,
        *,
        params: Mapping[str, Any] | None = None,
        evidence: RunEvidence | None = None,
        run_id: str | None = None,
        operator: str | None = None,
        facts: FactBase | None = None,
        subject: Any | None = None,
    ) -> ScenarioRun:
        """Run once on ``driver``: its in-game experiment when it has one, else our procedure."""
        merged = self.params(params)
        if driver.supports_experiment(self.experiment):
            run = await driver.run_experiment(self.experiment, merged, operator=operator)
            if run.validation_id != self.validation_id:
                raise ValueError(f"driver returned a {run.validation_id} run for {self.validation_id}")
            if not run.on_pinned_version:
                raise GameVersionUnverified(driver.name, f"the experiment ran on Minecraft {run.minecraft_version}, not {GAME_VERSION}")
            return run
        missing = driver.missing(self.requires)
        if missing:
            from ..driver import CAPABILITY_HINTS

            raise DriverCapabilityMissing(
                self.experiment, ", ".join(c.value for c in missing), driver.name, "; ".join(CAPABILITY_HINTS[c] for c in missing)
            )
        version, version_source = await driver.game_version()  # GameVersionUnverified (NotConfigured) before any command
        if version != GAME_VERSION:
            raise GameVersionUnverified(driver.name, f"the world runs Minecraft {version} ({version_source}), not {GAME_VERSION}")
        rid = run_id or new_run_id(self.experiment)
        lab = Lab(driver, evidence, scenario=self.experiment, facts=facts)
        ctx = ScenarioContext(lab=lab, params=merged, run_id=rid, operator=operator, facts=facts, subject=subject)
        started = utc_now_iso()
        status = "completed"
        world = WorldInfo()
        try:
            world = await driver.world_info()
            await self.procedure(ctx)
        except ScenarioAborted as exc:
            status = "aborted"
            ctx.note(f"aborted: {exc}")
        except (CommandFailed, ReplyParseError, RconError) as exc:
            status = "error"
            ctx.note(f"error: {exc}")
        finally:
            await lab.restore()
        refs = list(ctx.evidence_refs)
        if evidence is not None:
            refs.insert(0, evidence.log_ref)
        return ScenarioRun(
            run_id=rid,
            experiment=self.experiment,
            validation_id=self.validation_id,
            fact_ids=self.fact_ids,
            driver=driver.name,
            mode=self.mode,
            operator=operator,
            minecraft_version=version,
            version_source=version_source,
            world=world,
            params=merged,
            started_at=started,
            finished_at=utc_now_iso(),
            status=status,  # type: ignore[arg-type]
            samples=tuple(ctx.samples),
            marks=tuple(ctx.marks),
            summary=ctx.summary,
            evidence_refs=tuple(refs),
            notes="\n".join(ctx.notes) or None,
        )

    @abc.abstractmethod
    async def procedure(self, ctx: ScenarioContext) -> None:
        """Our RCON + bridge procedure; appends samples to ``ctx``."""

    @abc.abstractmethod
    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        """Apply the pass criterion to ``runs`` (other validation ids are ignored)."""

    # -- evaluation helpers -------------------------------------------------------------------------------------
    def own_runs(self, runs: Iterable[ScenarioRun]) -> list[ScenarioRun]:
        """Completed runs of this validation id measured on the pinned game version."""
        return [r for r in runs if r.validation_id == self.validation_id and r.status == "completed" and r.on_pinned_version]

    @staticmethod
    def recorded(facts: FactBase, fact_id: str) -> Fact:
        return facts.get(fact_id)

    def decide(
        self,
        fact_id: str,
        decision: FactDecision,
        reason: str,
        *,
        value: FactValue = None,
        n: int = 0,
        agrees: bool | None = None,
        target: int | None = None,
    ) -> FactVerdict:
        if fact_id not in self.fact_ids:
            raise ValueError(f"{self.validation_id} does not decide {fact_id}")
        return FactVerdict(
            fact_id=fact_id,
            validation_id=self.validation_id,
            decision=decision,
            measured_value=value if decision is not FactDecision.INCONCLUSIVE else None,
            reason=reason,
            samples_used=n,
            sample_target=self.sample_target if target is None else target,
            agrees_with_recorded=agrees,
        )

    def inconclusive(self, fact_id: str, reason: str, *, n: int = 0) -> FactVerdict:
        return self.decide(fact_id, FactDecision.INCONCLUSIVE, reason, n=n)

    def refute(
        self,
        facts: FactBase,
        fact_id: str,
        reason: str,
        *,
        safe_value: FactValue = None,
        n: int = 0,
        target: int | None = None,
        value: FactValue = None,
    ) -> FactVerdict:
        """A measurement that contradicts (or cannot support) the recorded value of ``fact_id``.

        * The fact has a conservative branch: ``conflicting`` (``value`` is the measured value
          kept for the record; gates keep using the conservative value).
        * No conservative branch and a measured ``safe_value`` (the worst case the data shows):
          ``validated`` with that value, so ``FactBase.value`` returns it instead of the refuted one.
        * No conservative branch and nothing safe to write: ``inconclusive`` (reported, with the
          reason; see the core change request in docs/modules/validation.md).
        """
        if facts.get(fact_id).conservative_value is not None:
            return self.decide(fact_id, FactDecision.CONFLICTING, reason, value=value, n=n, agrees=False, target=target)
        if safe_value is not None:
            return self.decide(fact_id, FactDecision.VALIDATED, f"{reason}; no conservative branch, so the measured worst case is recorded", value=safe_value, n=n, agrees=False, target=target)
        return self.decide(fact_id, FactDecision.INCONCLUSIVE, f"refuted but unsafe to record: {reason} (the fact has no conservative branch and no safe measured value)", n=n, target=target)

    def verdict(
        self,
        runs: Sequence[ScenarioRun],
        verdicts: Iterable[FactVerdict],
        *,
        passed: bool | None,
        details: Mapping[str, Any] | None = None,
        calibration: Mapping[str, Any] | None = None,
    ) -> ScenarioVerdict:
        fv = {v.fact_id: v for v in verdicts}
        for fid in self.fact_ids:  # every fact of the row gets a decision
            fv.setdefault(fid, self.inconclusive(fid, "not measured by these runs"))
        return ScenarioVerdict(
            validation_id=self.validation_id,
            scenario=self.scenario_ref,
            run_ids=tuple(r.run_id for r in runs),
            facts=tuple(fv[f] for f in self.fact_ids),
            passed=passed,
            criterion=self.spec.test.pass_criterion,
            details=dict(details or {}),
            calibration=dict(calibration) if calibration is not None else None,
        )
