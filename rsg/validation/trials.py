"""Trial engine shared by the five set pieces and the recovery drills.

A **trial** is one fresh setup of a scenario followed by up to ``1 + max_retries`` attempts by a
:class:`SubjectAgent` (the agent's skills on a real body). After each attempt the spec's
optional **settle** stage lets the world play out what the drill is about (the rest of the
night, the creeper's fuse) and then the spec's ground-truth checks judge it
(:mod:`rsg.validation.checks`); the trial passes when any attempt passes ("after retries", the
B3 bar). The subject's time limit covers its own attempt only; the settle time is recorded
separately. While an attempt runs, an optional observer polls the world (for example the
portal frame cells, to record each placement's result for V01).

The subject is told only what a player would know: :class:`AttemptContext` carries the setup
anchors named in the spec's ``subject_anchor_keys`` allow-list (site positions a practice map
would show). Everything else a setup records -- the stronghold the judge located, item and
death baselines, the kit to recover -- stays with the judge.

Each score records the timing tier it was measured in (``pause`` only when the driver can
pause the subject, otherwise ``realtime``) and, for specs with branches (the spawner bunker with
or without a fire-resistance potion), the branch; only the spec's deciding branch may meet the
target.

Scores follow ``rsg.eval.scenarios`` semantics: the pass rate after retries over trials, the
first-try rate, a Wilson 95% interval, and ``meets_target`` against
``set_piece_pass_rate_after_retries_min`` (benchmarks.yaml). ``meets_target`` stays ``None``
until there are enough trials for the target to be expressible (``ceil(1 / (1 - target))``,
i.e. 100 trials for 99%), and a trial whose checks could not be evaluated counts as a failure.
"""

from __future__ import annotations

import asyncio
import math
from typing import Any, Awaitable, Callable, ClassVar, Literal, Mapping, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.bodylock import Lease
from rsg.core.catalogs import load_benchmarks
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.skill import SkillContext, SkillRegistry, run_skill_call
from rsg.core.units import Dimension

from .checks import CheckResult, GroundTruthCheck, evaluate_check
from .driver import DriverCapability, ValidationDriver
from .errors import CommandFailed, RconError, ReplyParseError
from .evidence import EvidenceStore, RunEvidence
from .lab import Lab
from .results import new_run_id
from .stats import median, quantile, wilson_interval

AttemptStatus = Literal["succeeded", "partial", "failed", "unverified", "unavailable", "cancelled", "timeout", "error"]


class AttemptContext(BaseModel):
    """What the subject is told about one attempt (positions are ground truth from the setup)."""

    model_config = ConfigDict(frozen=True)

    spec_id: str
    kind: Literal["set_piece", "drill"]
    trial: int
    attempt: int
    skills: tuple[str, ...]
    anchors: dict[str, Any]
    kit: dict[str, int]
    time_limit_ticks: int
    params: dict[str, Any] = Field(default_factory=dict)


class AttemptReport(BaseModel):
    """The subject's own account of an attempt (never trusted for the verdict)."""

    model_config = ConfigDict(frozen=True)

    status: AttemptStatus
    reason: str | None = None
    outcomes: tuple[dict[str, Any], ...] = ()
    anchors: dict[str, Any] = Field(default_factory=dict)  # e.g. where it built the frame or the bank chest
    detail: dict[str, Any] = Field(default_factory=dict)


@runtime_checkable
class SubjectAgent(Protocol):
    """The agent under test (skills on a body). The runner wires it; tests use scripted subjects."""

    name: str

    async def attempt(self, ctx: AttemptContext) -> AttemptReport: ...


ContextFactory = Callable[[SkillCall], Awaitable[tuple[SkillContext, Lease]]]


class SkillSubject:
    """Runs a spec's skills in order through ``run_skill_call`` (the production executor).

    ``make_context(call)`` returns the :class:`~rsg.core.skill.SkillContext` and the body lease
    for one call (the runner builds it from its world model, clock, pause controller, ledgers
    and fact base). The first non-succeeded outcome ends the attempt. A missing skill makes the
    attempt ``unavailable``; it is never skipped as if it had worked.
    """

    def __init__(self, registry: SkillRegistry, make_context: ContextFactory, *, name: str = "skills", issued_by: Issuer = Issuer.SCENARIO, stage_epoch: int = 0) -> None:
        self.registry = registry
        self.make_context = make_context
        self.name = name
        self.issued_by = issued_by
        self.stage_epoch = stage_epoch

    async def attempt(self, ctx: AttemptContext) -> AttemptReport:
        outcomes: list[dict[str, Any]] = []
        for name in ctx.skills:
            if name not in self.registry:
                return AttemptReport(status="unavailable", reason=f"skill {name} is not registered", outcomes=tuple(outcomes))
            params = dict(ctx.params.get("skill_params", {}).get(name, {}))
            call = self.registry.make_call(name, params, issued_by=self.issued_by, stage_epoch=self.stage_epoch)
            sctx, lease = await self.make_context(call)
            try:
                outcome: Outcome = await run_skill_call(self.registry.get(name), sctx)
            finally:
                lease.release()
            outcomes.append({"skill": name, "status": outcome.status.value, "reason": outcome.reason, "ticks": outcome.ticks_used})
            if outcome.status.value != "succeeded":
                status: AttemptStatus = "unavailable" if outcome.status.value == "unavailable" else "failed"
                return AttemptReport(status=status, reason=outcome.reason, outcomes=tuple(outcomes))
        return AttemptReport(status="succeeded", outcomes=tuple(outcomes))


SetupFn = Callable[[Lab, "TrialSpec", int, Mapping[str, Any]], Awaitable[dict[str, Any]]]
ObserverFn = Callable[[Lab, Mapping[str, Any], asyncio.Event], Awaitable[dict[str, Any]]]


class Settle(BaseModel):
    """What the world must play out after the subject's attempt and before the checks.

    * ``until_morning`` -- until the day time wrapped past the setup's ``start_daytime`` anchor
      (the night is over: daytime 0 is sunrise) or reached ``dawn_daytime`` when given;
    * ``until_absent`` -- until no entity matches ``selector`` (in ``dimension``).

    The stage ends at ``limit_s`` of game time at the latest; the checks then run either way and
    the record says whether the condition was reached.
    """

    model_config = ConfigDict(frozen=True)

    kind: Literal["until_morning", "until_absent"]
    limit_s: float = Field(gt=0)
    poll_ticks: int = Field(default=20, ge=1)
    selector: str | None = None
    dimension: Dimension | None = None
    dawn_daytime: int | None = None


class TrialSpec(BaseModel):
    """A set piece or a recovery drill: setup, subject skills, ground-truth checks, limits."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    kind: ClassVar[Literal["set_piece", "drill"]] = "set_piece"

    id: str
    title: str
    skills: tuple[str, ...]
    dimension: Dimension
    kit: dict[str, int] = Field(default_factory=dict)
    checks: tuple[GroundTruthCheck, ...]
    time_limit_s: float = Field(gt=0)
    max_retries: int = Field(default=2, ge=0)
    default_trials: int = Field(default=100, ge=1)
    requires: frozenset[DriverCapability] = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    practice_scenario: str | None = None  # rsg-practice scenario id for the mod driver
    sim_scenario: str | None = None  # M09 SimBody scenario of the same set piece
    validation_ids: tuple[str, ...] = ()
    notes: str = ""
    subject_anchor_keys: tuple[str, ...] = ()  # setup anchors a player would know; all others stay with the judge
    settle: Settle | None = None
    branch_param: str | None = None  # a param that selects a variant of the spec (e.g. "fire_resistance")
    branch_default: Any = None  # its value when the param is not given
    deciding_branch: Any = None  # the branch whose score may meet the target (the harder one)

    def branch_of(self, params: Mapping[str, Any]) -> Any:
        return None if self.branch_param is None else params.get(self.branch_param, self.branch_default)

    def subject_anchors(self, anchors: Mapping[str, Any]) -> dict[str, Any]:
        """The allow-listed anchors the subject may see."""
        return {k: anchors[k] for k in self.subject_anchor_keys if k in anchors}


class AttemptRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    attempt: int
    subject_status: str
    subject_reason: str | None = None
    checks: tuple[CheckResult, ...] = ()
    passed: bool
    judged: bool
    ticks: int | None = None
    observed: dict[str, Any] = Field(default_factory=dict)
    subject_detail: dict[str, Any] = Field(default_factory=dict)
    settle_ticks: int | None = None  # world time after the attempt before the checks (not the subject's)
    settled: bool | None = None  # the settle condition was reached (None: the spec has no settle stage)


class TrialRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    spec_id: str
    trial: int
    run_id: str
    anchors: dict[str, Any] = Field(default_factory=dict)
    attempts: tuple[AttemptRecord, ...] = ()
    setup_error: str | None = None

    @property
    def passed(self) -> bool:
        return any(a.passed for a in self.attempts)

    @property
    def first_try_passed(self) -> bool:
        return bool(self.attempts) and self.attempts[0].passed

    @property
    def ticks_to_pass(self) -> int | None:
        total = 0
        for a in self.attempts:
            if a.ticks is None:
                return None
            total += a.ticks
            if a.passed:
                return total
        return None


class TrialScore(BaseModel):
    model_config = ConfigDict(frozen=True)

    spec_id: str
    trials: int
    passes_after_retries: int
    first_try_passes: int
    unjudged_attempts: int
    setup_errors: int
    rate_after_retries: float | None
    first_try_rate: float | None
    ci95: tuple[float, float] | None
    target: float
    min_trials_for_target: int
    meets_target: bool | None
    median_ticks_to_pass: float | None
    p90_ticks_to_pass: float | None
    max_retries: int
    timing_tier: Literal["pause", "realtime"] = "realtime"  # pause only when the driver could pause the subject
    branch: str | None = None  # e.g. "fire_resistance=False"
    decides_target: bool = True  # False for a branch that may not meet the target on its own


def set_piece_target() -> float:
    """``set_piece_pass_rate_after_retries_min`` from benchmarks.yaml (0.99)."""
    return float(load_benchmarks()["pass_bars"]["set_piece_pass_rate_after_retries_min"])


def min_trials_for(target: float) -> int:
    """Fewest trials for which one failure still allows ``rate >= target`` to be a meaningful claim."""
    if not 0 < target < 1:
        raise ValueError("target must be in (0, 1)")
    return math.ceil(1.0 / (1.0 - target) - 1e-9)


def score_trials(
    spec_id: str,
    records: Sequence[TrialRecord],
    *,
    target: float | None = None,
    max_retries: int = 2,
    timing_tier: Literal["pause", "realtime"] = "realtime",
    branch: str | None = None,
    decides_target: bool = True,
) -> TrialScore:
    tgt = set_piece_target() if target is None else target
    n = len(records)
    passes = sum(1 for r in records if r.passed)
    first = sum(1 for r in records if r.first_try_passed)
    unjudged = sum(1 for r in records for a in r.attempts if not a.judged)
    times = [float(t) for t in (r.ticks_to_pass for r in records) if t is not None]
    rate = None if n == 0 else passes / n
    need = min_trials_for(tgt)
    return TrialScore(
        spec_id=spec_id,
        trials=n,
        passes_after_retries=passes,
        first_try_passes=first,
        unjudged_attempts=unjudged,
        setup_errors=sum(1 for r in records if r.setup_error),
        rate_after_retries=rate,
        first_try_rate=None if n == 0 else first / n,
        ci95=wilson_interval(passes, n),
        target=tgt,
        min_trials_for_target=need,
        meets_target=None if (rate is None or n < need or not decides_target) else rate >= tgt,
        median_ticks_to_pass=median(times),
        p90_ticks_to_pass=quantile(times, 0.9),
        max_retries=max_retries,
        timing_tier=timing_tier,
        branch=branch,
        decides_target=decides_target,
    )


class TrialRunner:
    """Runs trials of :class:`TrialSpec` s on a driver with a subject agent."""

    def __init__(
        self,
        driver: ValidationDriver,
        subject: SubjectAgent | None,
        setups: Mapping[str, SetupFn],
        *,
        observers: Mapping[str, ObserverFn] | None = None,
        bus: EventBus | None = None,
        evidence: EvidenceStore | None = None,
        event_factory: Callable[..., Any] | None = None,
        facts: FactBase | None = None,
    ) -> None:
        self.facts = facts  # game numbers for the Lab (a normal player's max health)
        self.driver = driver
        self.subject = subject
        self.setups = dict(setups)
        self.observers = dict(observers or {})
        self.bus = bus
        self.evidence = evidence
        self.event_factory = event_factory

    def _check_ready(self, spec: TrialSpec) -> None:
        missing = self.driver.missing(spec.requires)
        if missing:
            from .driver import CAPABILITY_HINTS
            from .errors import DriverCapabilityMissing

            raise DriverCapabilityMissing(spec.id, ", ".join(c.value for c in missing), self.driver.name, "; ".join(CAPABILITY_HINTS[c] for c in missing))
        if self.subject is None:
            raise NotConfigured(
                f"validation.{spec.id}",
                "pass a SubjectAgent (rsg.validation.trials.SkillSubject over the skill registry and a body) to run set pieces and drills",
                doc="docs/modules/validation.md#set-pieces",
            )
        if spec.id not in self.setups:
            raise KeyError(f"no setup routine for {spec.id}")

    def timing_tier(self) -> Literal["pause", "realtime"]:
        """``pause`` only when the driver can pause the subject (a dedicated server never pauses)."""
        return "pause" if self.driver.has(DriverCapability.PAUSE) else "realtime"

    async def run(self, spec: TrialSpec, *, trials: int | None = None, params: Mapping[str, Any] | None = None, target: float | None = None) -> tuple[TrialScore, list[TrialRecord]]:
        self._check_ready(spec)
        p = dict(params or {})
        records: list[TrialRecord] = []
        for t in range(trials if trials is not None else spec.default_trials):
            records.append(await self.trial(spec, t, p))
        branch_value = spec.branch_of(p)
        branch = None if spec.branch_param is None else f"{spec.branch_param}={branch_value}"
        decides = spec.branch_param is None or branch_value == spec.deciding_branch
        score = score_trials(
            spec.id, records, target=target, max_retries=spec.max_retries,
            timing_tier=self.timing_tier(), branch=branch, decides_target=decides,
        )
        return score, records

    async def trial(self, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> TrialRecord:
        self._check_ready(spec)
        assert self.subject is not None
        run_id = new_run_id(spec.id)
        ev: RunEvidence | None = self.evidence.for_run(spec.id, run_id) if self.evidence is not None else None
        lab = Lab(self.driver, ev, scenario=spec.id, facts=self.facts)
        attempts: list[AttemptRecord] = []
        anchors: dict[str, Any] = {}
        setup_error: str | None = None
        try:
            try:
                anchors = await self.setups[spec.id](lab, spec, trial, params)
            except Exception as exc:  # a broken setup is reported, never scored as a pass
                setup_error = repr(exc)
                lab.log("setup_failed", error=setup_error)
                return TrialRecord(spec_id=spec.id, trial=trial, run_id=run_id, anchors=anchors, setup_error=setup_error)
            limit_ticks = int(spec.time_limit_s * 20)
            for a in range(1 + spec.max_retries):
                ctx = AttemptContext(
                    spec_id=spec.id, kind=spec.kind, trial=trial, attempt=a, skills=spec.skills,
                    anchors=spec.subject_anchors(anchors), kit=dict(spec.kit), time_limit_ticks=limit_ticks,
                    params={k: v for k, v in params.items() if not k.startswith("_")},
                )
                rec = await self._attempt(lab, spec, ctx, anchors)
                attempts.append(rec)
                if rec.passed:
                    break
            return TrialRecord(spec_id=spec.id, trial=trial, run_id=run_id, anchors=anchors, attempts=tuple(attempts))
        finally:
            await lab.restore()
            if ev is not None:
                ev.close()
            if self.bus is not None and self.event_factory is not None:
                self.bus.publish(
                    self.event_factory(
                        spec.id, trial, len(attempts),
                        any(x.passed for x in attempts) if attempts else (None if setup_error else False),
                        {"setup_error": setup_error} if setup_error else {},
                    )
                )

    async def _attempt(self, lab: Lab, spec: TrialSpec, ctx: AttemptContext, anchors: dict[str, Any]) -> AttemptRecord:
        assert self.subject is not None
        t0 = await lab.game_time()
        stop = asyncio.Event()
        observer = self.observers.get(spec.id)
        obs_task = asyncio.create_task(observer(lab, anchors, stop)) if observer is not None else None
        try:
            report = await asyncio.wait_for(self.subject.attempt(ctx), timeout=max(1.0, spec.time_limit_s * 1.5))
        except asyncio.TimeoutError:
            report = AttemptReport(status="timeout", reason="wall-clock limit exceeded")
        except NotConfigured as exc:
            report = AttemptReport(status="unavailable", reason=str(exc))
        finally:
            stop.set()
        observed: dict[str, Any] = {}
        if obs_task is not None:
            try:
                observed = await obs_task
            except Exception as exc:  # observation is evidence, not the verdict
                observed = {"observer_error": repr(exc)}
        t1 = await lab.game_time()
        settle_ticks: int | None = None
        settled: bool | None = None
        settle_error: str | None = None
        if spec.settle is not None:
            try:
                settled, settle_ticks = await self._settle(lab, spec.settle, anchors)
            except (KeyError, ValueError, CommandFailed, ReplyParseError, RconError) as exc:  # unjudgeable, never a pass
                settled, settle_error = False, repr(exc)
                observed = {**observed, "settle_error": settle_error}
        merged = {**anchors, **{f"subject.{k}": v for k, v in report.anchors.items()}}
        checks = [await evaluate_check(c, lab, merged) for c in spec.checks]
        judged = settle_error is None and all(c.passed is not None for c in checks)
        passed = judged and all(c.passed for c in checks) and (t1 - t0) <= ctx.time_limit_ticks
        lab.log("attempt", spec=spec.id, trial=ctx.trial, attempt=ctx.attempt, subject=report.status, passed=passed, settled=settled, settle_ticks=settle_ticks)
        return AttemptRecord(
            attempt=ctx.attempt,
            subject_status=report.status,
            subject_reason=report.reason,
            checks=tuple(checks),
            passed=passed,
            judged=judged,
            ticks=t1 - t0,
            observed=observed,
            subject_detail=dict(report.detail),
            settle_ticks=settle_ticks,
            settled=settled,
        )

    @staticmethod
    async def _settle(lab: Lab, settle: Settle, anchors: Mapping[str, Any]) -> tuple[bool, int]:
        """Wait until the settle condition holds (or its limit); ``(reached, ticks waited)``."""
        start_tick = await lab.game_time()
        if settle.kind == "until_morning":
            start = anchors.get("start_daytime")
            if not isinstance(start, (int, float)):
                raise KeyError("an until_morning settle needs the start_daytime anchor")

            async def cond() -> bool:
                t = await lab.daytime()
                return t < int(start) % 24000 or (settle.dawn_daytime is not None and t >= settle.dawn_daytime)

        else:
            if settle.selector is None:
                raise ValueError("an until_absent settle needs a selector")
            sel = settle.selector

            async def cond() -> bool:
                return await lab.count(sel, dimension=settle.dimension) == 0

        waited = await lab.wait_until(cond, timeout_ticks=int(settle.limit_s * 20), poll_ticks=settle.poll_ticks)
        return waited is not None, await lab.game_time() - start_tick
