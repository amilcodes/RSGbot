"""Shared runtime of the survival skills: the per-call run state and the skill class.

:class:`SurvivalRun` wraps one :class:`~rsg.core.skill.SkillContext`: it binds the motor
primitives (:class:`~rsg.motor.Motor`), the survival config and facts, and accumulates the
observational evidence and the proposed ledger deltas of every primitive that succeeded.
Skills stop early by raising :class:`SkillFailure` (or letting a ``MotorAbort`` through);
:class:`SurvivalSkill` turns either into an :class:`~rsg.core.outcome.Outcome`:

* success with observational evidence  -> SUCCEEDED (``core.ok``);
* success without it                    -> UNVERIFIED (never upgraded);
* a failure with ``partial`` and evidence -> PARTIAL with the failure's reason;
* any other failure                     -> FAILED (or CANCELLED / UNAVAILABLE for those reasons).

``NotConfigured``, lease loss, pause errors and cancellation propagate to
:func:`~rsg.core.skill.run_skill_call`, which maps them.

Early-game study (docs/STUDY_EARLY_GAME.md; flags in ``ctx.extras["commander.study_flags"]``, absent = all off):
``run.receipt`` (R1, :mod:`rsg.skills.receipt`) collects what the skill measured and :func:`drive` hands the receipt to
the sink on every exit, the cancellation path included. With every flag off ``run.receipt`` is None and nothing changes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Iterable

from pydantic import BaseModel

from rsg.core.directive import RiskPolicy
from rsg.core.events import Event
from rsg.core.evidence import Evidence
from rsg.core.ledger import LedgerDelta
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome, OutcomeStatus, reason_registered
from rsg.core.predicates import PredicateSpec
from rsg.core.skill import RiskClass, SkillContext, SkillSpec
from rsg.core.worldview import WorldView
from rsg.motor import Motor, MotorAbort, MotorResult
from rsg.motor import safe_idle as motor_safe_idle
from rsg.motor.sense import Snapshot
from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, ReceiptBuilder, study_flags

from . import reasons  # noqa: F401  (registers the survival.* reason codes)
from .config import SurvivalConfig
from .facts import SurvivalFacts

log = logging.getLogger(__name__)

MAX_EVIDENCE = 48

DEADLY: frozenset[str] = frozenset({"core.death", "motor.took_damage", "motor.fell"})
"""Motor reasons meaning the body died, was hurt or fell: a skill stops instead of retrying."""
DEADLY_OR_BLIND: frozenset[str] = DEADLY | {"motor.f3_unreadable"}
""":data:`DEADLY`, or the F3 screen is unreadable (position and facing unknown): no blind retry either."""


class SkillFailure(Exception):
    """Stop the skill with a registered reason; ``partial`` keeps the evidence gathered so far."""

    def __init__(self, reason: str, detail: str = "", *, partial: bool = False, retryable: bool = False, data: dict[str, Any] | None = None) -> None:
        if not reason_registered(reason):
            raise ValueError(f"reason code {reason!r} is not registered")
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail
        self.partial = partial
        self.retryable = retryable
        self.data = dict(data or {})

    @classmethod
    def from_motor(cls, r: MotorResult, *, partial: bool | None = None) -> "SkillFailure":
        return cls(r.reason, r.detail, partial=r.partial if partial is None else partial, retryable=r.data.get("retryable") is True, data=dict(r.data))


class SurvivalRun:
    """Per-call state: motor, config, facts, evidence, deltas and data."""

    def __init__(self, ctx: SkillContext) -> None:
        self.ctx = ctx
        self.m = Motor(ctx)
        self.mc = self.m.mc
        self.cfg = SurvivalConfig.from_extras(ctx.extras)
        self.facts = SurvivalFacts(ctx.facts, self.mc.facts)
        self.evidence: list[Evidence] = []
        self.deltas: list[LedgerDelta] = []
        self.data: dict[str, Any] = {}
        self.notes: list[str] = []
        # mob classes that must never be hit (an angry piglin heard near): digging is refused while one
        # may stand on the crosshair line (Builder.clear); set by the threat response
        self.never_hit: tuple[str, ...] = ()
        # the early-game study (all None / empty with every study flag off: nothing below runs)
        self.flags: frozenset[str] = study_flags(ctx.extras)
        self.receipt: ReceiptBuilder | None = ReceiptBuilder(ctx.call.call_id, ctx.call.skill) if self.flags else None
        self.start_tick: int | None = ctx.clock.igt_ticks() if self.flags else None
        self.progress: Any = None  # R3 ProgressPolicy of a gathering loop (start_progress)
        self.request: Any = None  # R2 RequestState of a resumable skill (open_request)

    # -- shortcuts ---------------------------------------------------------------------------------------
    @property
    def name(self) -> str:
        return self.ctx.call.skill

    @property
    def risk(self) -> RiskPolicy:
        return self.mc.risk

    @property
    def view(self) -> WorldView:
        return self.ctx.view

    def now_tick(self) -> int:
        return self.ctx.clock.igt_ticks()

    async def snap(self, *need: ObsChannel) -> Snapshot:
        return await self.mc.snap(*need)

    async def fresh_view(self) -> WorldView:
        """A view from after this point: the provider's next view (the WorldModel's own tick,
        normally within one perception frame), or the latest one after ``timeout``."""
        seq = self.ctx.view.seq
        await self.mc.snap()  # one capture: a provider fed by captures ticks on it
        try:
            return await self.ctx.views.next_view(seq, timeout_s=1.0)
        except Exception:  # noqa: BLE001 - a provider without fresh views still has a latest one
            return self.ctx.view

    def publish(self, event: Event) -> None:
        self.ctx.bus.publish(event)

    def note(self, text: str) -> None:
        self.notes.append(text)

    # -- evidence ------------------------------------------------------------------------------------------
    def add_evidence(self, evidence: Iterable[Evidence | None]) -> None:
        for e in evidence:
            if e is not None:
                self.evidence.append(e)

    def keep(self, r: MotorResult) -> MotorResult:
        """Accumulate a primitive's evidence and ledger proposals (whatever its status)."""
        self.add_evidence(r.evidence)
        self.deltas.extend(r.deltas)
        return r

    def require(self, r: MotorResult, *, partial: bool | None = None) -> MotorResult:
        """Keep ``r`` and stop the skill with its reason unless it succeeded."""
        self.keep(r)
        if not r.ok:
            raise SkillFailure.from_motor(r, partial=bool(self.evidence) if partial is None else partial)
        return r

    def fail(self, reason: str, detail: str = "", *, partial: bool | None = None, retryable: bool = False, **data: Any) -> SkillFailure:
        return SkillFailure(reason, detail, partial=bool(self.evidence) if partial is None else partial, retryable=retryable, data=data)

    # -- outcomes ------------------------------------------------------------------------------------------
    def _trimmed(self) -> tuple[Evidence, ...]:
        ev = self.evidence
        if len(ev) <= MAX_EVIDENCE:
            return tuple(ev)
        return tuple(ev[:4] + ev[-(MAX_EVIDENCE - 4):])

    def _detail(self, detail: str) -> str:
        extra = "; ".join(self.notes[-4:])
        text = f"{detail} ({extra})" if extra and detail else (detail or extra)
        warn = self.mc.warnings_text()  # MotorConfig.safety "minimal": refusals that went ahead as warnings
        if warn:
            text = f"{text} | {warn}" if text else warn  # the skill's own words first: callers cut the detail
        return text[:500]

    def succeeded(self, detail: str = "") -> Outcome:
        call = self.ctx.call
        ev = self._trimmed()
        if not any(not e.is_derived for e in ev):
            return Outcome.unverified(call, self._detail(detail or "no observational evidence"), ledger_deltas=tuple(self.deltas))
        return Outcome(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.SUCCEEDED, reason="core.ok", evidence=ev, ledger_deltas=tuple(self.deltas), detail=self._detail(detail))

    def unverified(self, detail: str) -> Outcome:
        """The action ran but perception could not confirm its goal (the supervisor treats it as a failure)."""
        call = self.ctx.call
        return Outcome(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.UNVERIFIED, reason="core.evidence_missing", evidence=self._trimmed(), ledger_deltas=tuple(self.deltas), detail=self._detail(detail))

    def failed(self, f: SkillFailure) -> Outcome:
        call = self.ctx.call
        ev = self._trimmed()
        common: dict[str, Any] = dict(call_id=call.call_id, skill=call.skill, reason=f.reason, evidence=ev, ledger_deltas=tuple(self.deltas), detail=self._detail(f.detail))
        if f.reason in ("core.not_configured", "core.unavailable"):
            return Outcome(status=OutcomeStatus.UNAVAILABLE, **common)
        if f.reason in ("core.cancelled", "core.preempted", "core.aborted"):
            return Outcome(status=OutcomeStatus.CANCELLED, **common)
        if f.partial and any(not e.is_derived for e in ev):
            return Outcome(status=OutcomeStatus.PARTIAL, **common)
        return Outcome(status=OutcomeStatus.FAILED, retryable=f.retryable, **common)


    # -- the study (R3 progress) ------------------------------------------------------------------------------------
    def start_progress(self, want: int) -> Any:
        """R3: the stop policy of a gathering loop for ``want`` more items (``rsg.skills.progress``), or None unless
        ``progress_stop`` or ``collect_loop`` is on. Its counters and blacklist live in the open request when R2 is on,
        so a resumed attempt keeps them. Sets ``run.progress``."""
        if not (self.flags & {"progress_stop", "collect_loop"}):
            return None
        from rsg.skills.progress import ProgressPolicy, ProgressSettings

        req = getattr(self, "request", None)
        state = req.state.setdefault("progress", {}) if req is not None else None
        black = req.blacklist if req is not None else None
        self.progress = ProgressPolicy(want, ProgressSettings.from_extras(self.ctx.extras), state, black, now_s=self.now_tick() / 20.0)
        return self.progress

    # -- the study (R2 requests) -------------------------------------------------------------------------------------
    async def open_request(self, **identity: Any) -> Any:
        """R2: open (or resume) this skill's request, keyed by the skill and ``identity`` (default: the call's params
        minus amounts; ``rsg.skills.request.request_key``). None unless ``resumable_skills`` is on and the planner
        installed the store. One F3 read gives the freshness position and dimension. Sets ``run.request`` and the
        receipt's request fields; a dropped stale request is named in the receipt's evidence."""
        if "resumable_skills" not in self.flags:
            return None
        from rsg.motor.context import F3
        from rsg.skills.request import REQUESTS_EXTRAS_KEY, request_key

        store = self.ctx.extras.get(REQUESTS_EXTRAS_KEY)
        if store is None:
            return None
        key = request_key(self.name, identity or self.ctx.call.params)
        s = await self.snap(F3)
        dim = getattr(s.dimension, "value", None) if s.dimension is not None else None
        r = store.open(self.name, key, pos=s.position, igt=self.now_tick() / 20.0, dim=dim)
        self.request = r
        if self.receipt is not None:
            self.receipt.request_id, self.receipt.attempt, self.receipt.interruptions = r.request_id, r.attempt, tuple(r.interruptions)
            why = store.last_restart.get(key)
            if why:
                self.receipt.evidence(f"earlier request not resumed ({why}): started fresh")
            if r.resumed:
                self.receipt.evidence(f"resumed {r.request_id} attempt {r.attempt}" + (f"; re-verify {', '.join(sorted(r.reverify))}" if r.reverify else ""))
        return r

    def _end_request(self, reason: str, handed: bool) -> None:
        """R2: an attempt ended: a hand-back keeps the request open (checkpoint at the last F3 position), the skill's own
        decision closes it. The receipt then says what a re-issue resumes."""
        r = self.request
        if r is None:
            return
        from rsg.skills.request import REQUESTS_EXTRAS_KEY

        store = self.ctx.extras.get(REQUESTS_EXTRAS_KEY)
        last = self.mc.last
        pos = last.position if last is not None else None
        if store is not None:
            store.end(r, reason=reason, handed_back=handed, pos=pos, igt=self.now_tick() / 20.0)
        if self.receipt is not None:
            self.receipt.interruptions = tuple(r.interruptions[:-1] if handed and r.open else r.interruptions)
            if handed and r.open:
                self.receipt.resume = r.summary()

    # -- the study's exits (R1 receipts, R2 requests) ---------------------------------------------------------------
    def _sink(self) -> Any:
        return self.ctx.extras.get(RECEIPTS_EXTRAS_KEY)

    def interrupted_reason(self) -> str:
        """Why the call is being ended from outside (the cancellation path): the same order ``run_skill_call`` checks."""
        if not self.ctx.body.lease_active:
            return "core.preempted"
        if self.ctx.cancel.cancelled:
            r = self.ctx.cancel.reason
            return r if r and reason_registered(r) else "core.cancelled"
        if self.start_tick is not None and self.ctx.clock.igt_ticks() - self.start_tick > self.ctx.call.tick_budget:
            return "core.timeout"
        return "core.aborted"

    def close(self, outcome: Outcome) -> None:
        """The skill decided how it ends: close (or, for its own cancel reasons, keep) the request and hand the receipt
        over (study flags only)."""
        if self.request is not None:
            from rsg.skills.request import handed_back

            self._end_request(outcome.reason, outcome.status is OutcomeStatus.CANCELLED and handed_back(outcome.reason))
        if self.receipt is None:
            return
        self.receipt.absorb(self.data)
        if self.progress is not None:
            self.progress.report(self.receipt)
        sink = self._sink()
        if sink is not None:
            sink.put(self.receipt.build(outcome))

    def close_interrupted(self, reason: str | None = None) -> None:
        """The call is being ended from outside (cancelled, preempted, timed out, a guard): report the progress so far.
        Never raises (it runs inside the cancellation path)."""
        if self.receipt is None and self.request is None:
            return
        try:
            r = reason or self.interrupted_reason()
            if self.request is not None:
                from rsg.skills.request import handed_back

                self._end_request(r, handed_back(r))
            if self.receipt is None:
                return
            self.receipt.absorb(self.data)
            if self.progress is not None:
                self.progress.report(self.receipt)
            sink = self._sink()
            if sink is not None:
                sink.put(self.receipt.build(None, reason=r))
        except Exception:  # noqa: BLE001 - reporting must never mask the cancellation
            log.exception("receipt on the cancellation path failed for %s", self.name)


Body = Callable[[SurvivalRun, Any], Awaitable[Outcome]]


def _exc_reason(exc: BaseException) -> str:
    """The reason ``run_skill_call`` gives a propagating exception (the receipt says the same)."""
    from rsg.core.errors import BodyLockLost, InputDenied, NotConfigured, WorldPausedError

    if isinstance(exc, NotConfigured):
        return "core.not_configured"
    if isinstance(exc, BodyLockLost):
        return "core.preempted"
    if isinstance(exc, WorldPausedError):
        return "core.world_paused"
    if isinstance(exc, InputDenied):
        return "core.input_denied"
    return "core.exception"


async def drive(run: SurvivalRun, body: Callable[[Any, Any], Awaitable[Outcome]], params: Any) -> Outcome:
    """Run a skill body and map its exits (shared by :class:`SurvivalSkill` and the Overworld ``FieldSkill``).

    A :class:`SkillFailure` or a ``MotorAbort`` becomes an outcome; ``NotConfigured``, lease loss, pause errors and
    cancellation propagate to ``run_skill_call``. With a study flag on, every exit also closes the receipt: the skill's
    own outcome, or (propagating exits) the progress so far under the interruption's reason."""
    try:
        try:
            out = await body(run, params)
        except SkillFailure as f:
            if run.receipt is not None:
                run.receipt.absorb(f.data)
            out = run.failed(f)
        except MotorAbort as abort:
            run.keep(abort.result)
            out = run.failed(SkillFailure.from_motor(abort.result, partial=bool(run.evidence)))
    except BaseException as exc:
        if run.flags:
            run.close_interrupted(None if isinstance(exc, asyncio.CancelledError) else _exc_reason(exc))
        raise
    if run.flags:
        run.close(out)
    return out


class SurvivalSkill:
    """A registered ``survival.*`` skill: typed params, gate tags, budgets and ``safe_idle``."""

    def __init__(self, spec: SkillSpec, body: Body) -> None:
        self.spec = spec
        self._body = body

    async def run(self, ctx: SkillContext) -> Outcome:
        run = SurvivalRun(ctx)
        params = self.spec.params_model.model_validate(ctx.call.params) if self.spec.params_model is not None else None
        return await drive(run, self._body, params)

    async def safe_idle(self, ctx: SkillContext) -> None:
        """Release everything and stand still, sneaking (keeps the player on any edge)."""
        await motor_safe_idle(ctx)


def make_spec(
    name: str,
    summary: str,
    params: type[BaseModel] | None,
    budget: int,
    max_budget: int,
    *,
    tags: tuple[str, ...] = (),
    risk: RiskClass = RiskClass.LOW,
    caps: tuple[str, ...] = (),
    phases: tuple[str, ...] = (),
    preconditions: tuple[PredicateSpec, ...] = (),
    milestones: tuple[str, ...] = (),
) -> SkillSpec:
    return SkillSpec(
        name=name,
        summary=summary,
        phases=phases,
        params_model=params,
        default_tick_budget=budget,
        max_tick_budget=max_budget,
        required_capabilities=caps,
        preconditions=preconditions,
        gate_tags=tags,
        risk=risk,
        milestones=milestones,
        realtime_safe_idle=True,
    )
