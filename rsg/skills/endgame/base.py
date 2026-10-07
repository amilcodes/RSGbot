"""Shared runtime of the endgame skills: the per-call run state and the skill class.

:class:`EndgameRun` extends the survival module's :class:`~rsg.skills.survival.SurvivalRun`
(motor primitives, survival config and facts, evidence, ledger deltas, ``SkillFailure``)
with the endgame config and facts, event publishing stamped with the IGT tick, and
:meth:`EndgameRun.subskill`, which runs another registered skill (a ``survival.*`` building
block such as ``survival.set_respawn``) inside this call's lease and folds its evidence in.

:class:`EndgameSkill` maps the body's result exactly like ``SurvivalSkill``:

* success with observational evidence  -> SUCCEEDED (``core.ok``);
* success without it                    -> UNVERIFIED (never upgraded);
* a failure with ``partial`` and evidence -> PARTIAL with the failure's reason;
* any other failure                     -> FAILED (or CANCELLED / UNAVAILABLE for those reasons).
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any, Awaitable, Callable

from pydantic import BaseModel

from rsg.core.events import Event
from rsg.core.outcome import Outcome, SkillCall
from rsg.core.predicates import PredicateSpec
from rsg.core.skill import RiskClass, Skill, SkillContext, SkillSpec
from rsg.core.units import Dimension
from rsg.motor import MotorAbort
from rsg.motor import safe_idle as motor_safe_idle
from rsg.skills.survival.base import SkillFailure, SurvivalRun, make_spec

from . import reasons  # noqa: F401  (registers the endgame.* reason codes)
from .config import EndgameConfig
from .facts import EndgameFacts

log = logging.getLogger(__name__)


class EndgameRun(SurvivalRun):
    """Per-call state of an endgame skill (motor, configs, facts, evidence, deltas, data)."""

    def __init__(self, ctx: SkillContext) -> None:
        super().__init__(ctx)
        self.ecfg = EndgameConfig.from_extras(ctx.extras)
        self.efacts = EndgameFacts(ctx.facts, self.mc.facts)

    def emit(self, event_type: type[Event], **fields: Any) -> Event:
        """Publish an ``endgame.*`` event for this call (``skill`` and ``tick`` filled in)."""
        ev = event_type(skill=self.name, tick=self.now_tick(), **fields)
        self.ctx.bus.publish(ev)
        return ev

    async def subskill(self, skill: Skill, params: dict[str, Any] | None = None) -> Outcome:
        """Run ``skill`` under this call's lease as a sub-call and keep its evidence and deltas.

        The sub-call inherits the issuer, directive and stage epoch; its tick budget is the
        smaller of this call's and the sub-skill's maximum (``run_skill_call`` still enforces
        this call's own budget around the whole skill).
        """
        spec = skill.spec
        clean = spec.validate_params(params or {})
        parent = self.ctx.call
        sub = SkillCall(
            skill=spec.name,
            params=clean,
            tick_budget=min(parent.tick_budget, spec.max_tick_budget),
            issued_by=parent.issued_by,
            directive_id=parent.directive_id,
            stage_epoch=parent.stage_epoch,
        )
        subctx = dataclasses.replace(self.ctx, call=sub)
        out = await skill.run(subctx)
        self.add_evidence(out.evidence)
        self.deltas.extend(out.ledger_deltas)
        self.note(f"{spec.name}: {out.status.value} {out.reason}")
        return out


Body = Callable[[EndgameRun, Any], Awaitable[Outcome]]


class EndgameSkill:
    """A registered ``endgame.*`` skill: typed params, gate tags, budgets and ``safe_idle``."""

    def __init__(self, spec: SkillSpec, body: Body) -> None:
        self.spec = spec
        self._body = body

    async def run(self, ctx: SkillContext) -> Outcome:
        run = EndgameRun(ctx)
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


IN_OVERWORLD = PredicateSpec(name="core.in_dimension", args={"dimension": Dimension.OVERWORLD.value})
IN_END = PredicateSpec(name="core.in_dimension", args={"dimension": Dimension.END.value})


def endgame_spec(
    name: str,
    summary: str,
    params: type[BaseModel] | None,
    budget: int,
    max_budget: int,
    *,
    tags: tuple[str, ...] = (),
    risk: RiskClass = RiskClass.LOW,
    phases: tuple[str, ...] = (),
    preconditions: tuple[PredicateSpec, ...] = (),
    milestones: tuple[str, ...] = (),
    dimension: Dimension | None = None,
) -> SkillSpec:
    """A ``SkillSpec`` with ``realtime_safe_idle`` set (every endgame skill implements it) and,
    for a skill that only works in one dimension, the ``core.in_dimension`` precondition (the
    option generator then never offers an End skill in the Overworld, or the reverse)."""
    pre = tuple(preconditions)
    if dimension is Dimension.OVERWORLD:
        pre = (IN_OVERWORLD, *pre)
    elif dimension is Dimension.END:
        pre = (IN_END, *pre)
    elif dimension is not None:
        raise ValueError(f"no endgame skill runs in {dimension.value}")
    return make_spec(name, summary, params, budget, max_budget, tags=tags, risk=risk, phases=phases, preconditions=pre, milestones=milestones)


__all__ = ["Body", "EndgameRun", "EndgameSkill", "IN_END", "IN_OVERWORLD", "SkillFailure", "endgame_spec"]
