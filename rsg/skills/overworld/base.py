"""Shared runtime of the ``overworld.*`` and ``portal.*`` skills.

:class:`FieldRun` extends the survival module's per-call run state
(:class:`~rsg.skills.survival.base.SurvivalRun`: the motor primitives, the survival config and
facts, evidence, ledger deltas, notes) with the Overworld and portal configs and
:class:`~rsg.skills.overworld.facts.FieldFacts`. Skills stop early by raising
:class:`~rsg.skills.survival.base.SkillFailure` (or letting a ``MotorAbort`` through);
:class:`FieldSkill` turns either into an :class:`~rsg.core.outcome.Outcome` with the same rules
as the survival skills:

* success with observational evidence  -> SUCCEEDED (``core.ok``);
* success without it                    -> UNVERIFIED (never upgraded);
* a failure with ``partial`` and evidence -> PARTIAL with the failure's reason;
* any other failure                     -> FAILED (or CANCELLED / UNAVAILABLE).

``NotConfigured``, lease loss, pause errors and cancellation propagate to
:func:`~rsg.core.skill.run_skill_call`, which maps them.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from pydantic import BaseModel

from rsg.core.outcome import Outcome
from rsg.core.predicates import PredicateSpec
from rsg.core.skill import RiskClass, SkillContext, SkillSpec
from rsg.core.units import Dimension, Facing, Vec3
from rsg.motor import MotorAbort
from rsg.motor import safe_idle as motor_safe_idle
from rsg.motor.context import F3
from rsg.motor.sense import Snapshot
from rsg.skills.survival.base import SkillFailure, SurvivalRun

from . import reasons  # noqa: F401  (registers the overworld.* and portal.* reason codes)
from .config import OverworldConfig, PortalConfig
from .facts import FieldFacts

log = logging.getLogger("rsg.skills.overworld")

IN_OVERWORLD = PredicateSpec(name="core.in_dimension", args={"dimension": Dimension.OVERWORLD.value})
"""Precondition shared by every skill of this module (the Overworld decision tree and the portal)."""


class FieldRun(SurvivalRun):
    """Per-call state: motor, survival config, Overworld and portal configs, field facts."""

    def __init__(self, ctx: SkillContext) -> None:
        super().__init__(ctx)
        self.ocfg = OverworldConfig.from_extras(ctx.extras)
        self.pcfg = PortalConfig.from_extras(ctx.extras)
        self.ff = FieldFacts(ctx.facts, self.mc.facts)
        self.last_facing: Facing | None = None
        """The facing of the last crosshair-scan look (open-loop scan turns start from it)."""

    def note(self, text: str) -> None:
        """A note for the outcome detail, also logged (the live run.log shows what a long skill did)."""
        super().note(text)
        log.info("%s: %s", self.name, text)

    def trace(self, text: str) -> None:
        """Log only (progress of a long skill; not part of the outcome detail)."""
        log.info("%s: %s", self.name, text)

    async def feet(self) -> tuple[Snapshot, Vec3]:
        """A fresh F3 read with the feet position (``motor.f3_unreadable`` when unknown)."""
        s = await self.snap(F3)
        if s.position is None:
            raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(self.evidence))
        return s, s.position

    async def require_overworld(self, wrong: str = "overworld.wrong_dimension", unknown: str = "overworld.perception_unknown") -> Snapshot:
        """Fail closed unless F3 shows the Overworld: ``unknown`` when the dimension is unread,
        ``wrong`` in another dimension."""
        s = await self.snap(F3)
        if s.dimension is None:
            raise SkillFailure(unknown, "dimension unknown (F3)")
        if s.dimension is not Dimension.OVERWORLD:
            raise SkillFailure(wrong, f"in {s.dimension.value}")
        return s

    def can_act(self) -> bool:
        """The body may still be driven: the lease is held and the call was not cancelled
        (cleanup after a failure acts only then; otherwise the new owner decides)."""
        return bool(self.ctx.body.lease_active) and not self.ctx.cancel.cancelled

    def day_time(self) -> int | None:
        """The clock's day-time estimate (None when unknown)."""
        return self.ctx.clock.snapshot().day_time_ticks


Body = Callable[[FieldRun, Any], Awaitable[Outcome]]


class FieldSkill:
    """A registered ``overworld.*`` / ``portal.*`` skill: typed params, gate tags, budgets, ``safe_idle``."""

    def __init__(self, spec: SkillSpec, body: Body) -> None:
        self.spec = spec
        self._body = body

    async def run(self, ctx: SkillContext) -> Outcome:
        run = FieldRun(ctx)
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


def field_spec(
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
    preconditions: tuple[PredicateSpec, ...] = (IN_OVERWORLD,),
    milestones: tuple[str, ...] = (),
) -> SkillSpec:
    """A :class:`SkillSpec` with this module's defaults (Overworld precondition, realtime safe idle)."""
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


__all__ = ["FieldRun", "FieldSkill", "IN_OVERWORLD", "SkillFailure", "field_spec"]
