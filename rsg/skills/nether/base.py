"""Shared runtime of the Nether skills: the per-call run state and the skill class.

:class:`NetherRun` is a :class:`~rsg.skills.survival.base.SurvivalRun` (the motor, evidence and
ledger proposals, and the survival building blocks: the placement solver, the bank chest,
travel and item collection) with the Nether config and facts added. :class:`NetherSkill` turns
a :class:`~rsg.skills.survival.base.SkillFailure` or a ``MotorAbort`` into an Outcome exactly as
the survival skills do:

* success with observational evidence  -> SUCCEEDED (``core.ok``);
* success without it                    -> UNVERIFIED (never upgraded);
* a failure with ``partial`` and evidence -> PARTIAL with the failure's reason;
* any other failure                     -> FAILED (or CANCELLED / UNAVAILABLE for those reasons).
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, TypeVar

from pydantic import BaseModel

from rsg.core.ledger import CoordKind
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.predicates import PredicateSpec
from rsg.core.provenance import Provenance
from rsg.core.skill import RiskClass, SkillContext, SkillSpec
from rsg.core.units import Dimension, Vec3
from rsg.motor import MotorAbort
from rsg.motor import safe_idle as motor_safe_idle
from rsg.motor.sense import Snapshot
from rsg.skills.survival.base import SkillFailure, SurvivalRun, make_spec as _survival_spec

from . import reasons  # noqa: F401  (registers the nether.* reason codes)
from .config import NetherConfig
from .facts import NetherFacts

F3 = ObsChannel.F3
HUD = ObsChannel.HUD
DETECTIONS = ObsChannel.DETECTIONS
HAZARDS = ObsChannel.HAZARDS
SUBTITLES = ObsChannel.SUBTITLES


class NetherRun(SurvivalRun):
    """Per-call state: motor, survival and Nether config, facts, evidence, deltas and data."""

    def __init__(self, ctx: SkillContext) -> None:
        super().__init__(ctx)
        self.ncfg = NetherConfig.from_extras(ctx.extras)
        self.facts = NetherFacts(ctx.facts, self.mc.facts)
        self.start_tick = ctx.clock.igt_ticks()

    def budget_left(self) -> int:
        """Game ticks left of this call's tick budget (``run_skill_call`` times the call out after)."""
        return self.ctx.call.tick_budget - (self.now_tick() - self.start_tick)

    def ghast_proof_materials(self) -> tuple[str, ...]:
        """The building blocks a ghast fireball cannot break (blast resistance at least the fact
        ``ghast.min_unbreakable_blast_resistance``; the survival config's list decides for a block
        without its own fact; without the threshold fact none counts: fail closed), best first."""
        return tuple(b for b in self.ncfg.building_blocks if self.nf.ghast_proof(b, self.cfg.ghast_proof_blocks))

    @property
    def nf(self) -> NetherFacts:
        assert isinstance(self.facts, NetherFacts)
        return self.facts

    async def position(self) -> tuple[Snapshot, Vec3]:
        """A fresh F3 position (fails closed with ``motor.f3_unreadable``; ``core.death`` on the death screen)."""
        s = await self.snap(F3)
        if s.position is None:
            self.raise_if_dead(s)
            raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(self.evidence))
        return s, s.position

    def raise_if_dead(self, s: Snapshot) -> None:
        """Stop the skill at once when the snapshot shows the death screen."""
        if s.dead is True:
            raise SkillFailure("core.death", "the player died", partial=bool(self.evidence))

    async def require_nether(self) -> Snapshot:
        """The skill runs only in the Nether: F3 must say so (unknown fails closed)."""
        s = await self.snap(F3)
        if s.dimension is None:
            raise SkillFailure("nether.perception_unknown", "dimension unknown (F3 unreadable)")
        if s.dimension is not Dimension.NETHER:
            raise SkillFailure("nether.wrong_dimension", f"in {s.dimension.value}")
        return s

    def propose(self, snap: Snapshot, kind: CoordKind, pos: Vec3, *, confidence: float, attrs: dict[str, Any], dimension: Dimension | None = None) -> str | None:
        """Propose a CoordinateBook entry anchored on a known F3 reading (the WorldModel decides)."""
        r = snap.reading(F3)
        if not r.known:
            return None
        dim = dimension or snap.dimension
        if dim is None:
            return None
        return self.ctx.coords.propose(
            kind,
            dim,
            pos,
            confidence=max(0.0, min(1.0, confidence)),
            provenance=r.provenance if confidence >= 0.9 else Provenance.CALCULATED,
            stamp=r.stamp,
            proposer=self.name,
            attrs=attrs,
        )


Body = Callable[[NetherRun, Any], Awaitable[Outcome]]
T = TypeVar("T")

REFUSED_LOOK = "motor.refused_enderman_look"


async def patient(run: NetherRun, step: Callable[[], Awaitable[T]], *, retries: int = 3, wait_ticks: int = 40) -> T:
    """Run ``step``; when it stops because an enderman wandered under the crosshair (the motor
    pitched the camera down, ``gate.enderman.never_look_at_head``), wait and run it again. Any
    other failure, and the last refusal, propagate (a MotorAbort as a :class:`SkillFailure`)."""
    for i in range(retries + 1):
        try:
            try:
                return await step()
            except MotorAbort as abort:
                run.keep(abort.result)
                raise SkillFailure.from_motor(abort.result, partial=bool(run.evidence)) from abort
        except SkillFailure as f:
            if f.reason != REFUSED_LOOK or i == retries:
                raise
            run.note("an enderman crossed the line of work: waiting")
            await run.mc.wait(wait_ticks)
    raise AssertionError("unreachable")  # pragma: no cover


class NetherSkill:
    """A registered ``nether.*`` skill: typed params, gate tags, budgets and ``safe_idle``."""

    def __init__(self, spec: SkillSpec, body: Body) -> None:
        self.spec = spec
        self._body = body

    async def run(self, ctx: SkillContext) -> Outcome:
        run = NetherRun(ctx)
        params = self.spec.params_model.model_validate(ctx.call.params) if self.spec.params_model is not None else None
        try:
            return await self._body(run, params)
        except SkillFailure as f:
            return run.failed(f)
        except MotorAbort as abort:
            run.keep(abort.result)
            return run.failed(SkillFailure.from_motor(abort.result, partial=bool(run.evidence)))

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
    """A ``nether.*`` spec (``realtime_safe_idle`` set: every skill implements ``safe_idle``)."""
    return _survival_spec(name, summary, params, budget, max_budget, tags=tags, risk=risk, caps=caps, phases=phases, preconditions=preconditions, milestones=milestones)


IN_NETHER = PredicateSpec(name="core.in_dimension", args={"dimension": Dimension.NETHER.value})
"""Precondition shared by every Nether skill except the exit (F3 dimension)."""

__all__ = ["IN_NETHER", "REFUSED_LOOK", "NetherRun", "NetherSkill", "SkillFailure", "make_spec", "patient"]
