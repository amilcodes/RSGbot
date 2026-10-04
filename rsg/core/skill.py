"""Skill specs, the skill context, the registry and the shared skill executor.

A skill is a set piece or primitive composition (portal cast, booth barter, spawner
bunker, eye alignment, crystal shooting ...) that runs under one body lease and returns
an :class:`~rsg.core.outcome.Outcome` derived from what perception saw afterwards.

:func:`run_skill_call` is the ONE executor every caller uses (supervisor executive,
reflexes, scenarios). It enforces the call's tick budget (game ticks, so pausing does
not burn budget), polls abort conditions against the latest WorldView, honours
cancellation and lease revocation, maps ``NotConfigured`` to an UNAVAILABLE outcome,
releases held keys, and publishes SkillStarted/SkillFinished.

Skills in the realtime tier must implement ``safe_idle`` (what the body does while upper
layers think): stand still sneaking, shield up, back off an edge, etc.
"""

import asyncio
import fnmatch
import logging
import re
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .bodylock import LeasedBody
from .clock import GameClock, PauseController
from .errors import BodyLockLost, InputDenied, NotConfigured, WorldPausedError
from .events import EventBus, SkillFinished, SkillStarted
from .knowledge import FactBase
from .ledger import CoordinateBook, InventoryLedger
from .outcome import Issuer, Outcome, OutcomeStatus, SkillCall, reason_registered
from .predicates import PredicateRegistry, PredicateSpec
from .ruleset import Ruleset
from .worldview import WorldView

log = logging.getLogger(__name__)

SKILL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+$")


class RiskClass(StrEnum):
    SAFE = "safe"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SkillSpec(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    name: str  # namespaced: "portal.cast", "nether.booth_barter", "survival.seal_in"
    summary: str = Field(max_length=200)  # one line for option lists / prompts
    phases: tuple[str, ...] = ()  # PhaseId values where it may be offered; () = any
    params_model: type[BaseModel] | None = None
    default_tick_budget: int = Field(gt=0)
    max_tick_budget: int = Field(gt=0)
    required_capabilities: tuple[str, ...] = ()  # BodyCapabilities boolean flags
    preconditions: tuple[PredicateSpec, ...] = ()
    gate_tags: tuple[str, ...] = ()  # matched by the gate catalog, e.g. "uses_bed", "melee", "lava_adjacent"
    risk: RiskClass = RiskClass.LOW
    milestones: tuple[str, ...] = ()
    realtime_safe_idle: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not SKILL_NAME_RE.match(v):
            raise ValueError(f"skill name {v!r} must be namespaced lower_snake (module.skill)")
        return v

    def validate_params(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.params_model is None:
            if params:
                raise ValueError(f"{self.name} takes no params")
            return {}
        return self.params_model.model_validate(params).model_dump(mode="json")

    def matches(self, pattern: str) -> bool:
        return fnmatch.fnmatchcase(self.name, pattern)


class CancellationToken:
    def __init__(self) -> None:
        self._event = asyncio.Event()
        self.reason: str | None = None

    def cancel(self, reason: str = "core.cancelled") -> None:
        self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


class WorldViewProvider(Protocol):
    """Implemented by rsg.worldmodel.WorldModel."""

    def latest(self) -> WorldView: ...

    async def next_view(self, after_seq: int, timeout_s: float | None = None) -> WorldView: ...


@dataclass
class SkillContext:
    call: SkillCall
    body: LeasedBody
    clock: GameClock
    pause: PauseController
    views: WorldViewProvider
    inventory: InventoryLedger  # propose_delta only (no writer key)
    coords: CoordinateBook  # propose only (no writer key)
    bus: EventBus
    facts: FactBase
    predicates: PredicateRegistry
    ruleset: Ruleset
    cancel: CancellationToken = field(default_factory=CancellationToken)
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("rsg.skill"))
    extras: dict[str, Any] = field(default_factory=dict)  # injected services (calculators, risk policy ...)

    @property
    def view(self) -> WorldView:
        return self.views.latest()

    def ticks_used(self, start_tick: int) -> int:
        return self.clock.igt_ticks() - start_tick


@runtime_checkable
class Skill(Protocol):
    spec: SkillSpec

    async def run(self, ctx: SkillContext) -> Outcome: ...

    async def safe_idle(self, ctx: SkillContext) -> None: ...


class SkillRegistry:
    def __init__(self) -> None:
        self._skills: dict[str, Skill] = {}

    def register(self, skill: Skill) -> None:
        name = skill.spec.name
        if name in self._skills:
            raise ValueError(f"skill {name!r} already registered")
        self._skills[name] = skill

    def get(self, name: str) -> Skill:
        return self._skills[name]

    def __contains__(self, name: str) -> bool:
        return name in self._skills

    def names(self) -> list[str]:
        return sorted(self._skills)

    def specs(self) -> list[SkillSpec]:
        return [self._skills[n].spec for n in self.names()]

    def make_call(
        self,
        name: str,
        params: dict[str, Any] | None = None,
        *,
        issued_by: Issuer,
        stage_epoch: int,
        tick_budget: int | None = None,
        abort_conditions: tuple[PredicateSpec, ...] = (),
        directive_id: str | None = None,
    ) -> SkillCall:
        spec = self.get(name).spec
        clean = spec.validate_params(params or {})
        budget = tick_budget if tick_budget is not None else spec.default_tick_budget
        if budget > spec.max_tick_budget:
            raise ValueError(f"tick budget {budget} exceeds {name}'s max {spec.max_tick_budget}")
        return SkillCall(
            skill=name,
            params=clean,
            tick_budget=budget,
            abort_conditions=abort_conditions,
            issued_by=issued_by,
            directive_id=directive_id,
            stage_epoch=stage_epoch,
        )


async def run_skill_call(skill: Skill, ctx: SkillContext, *, poll_interval_s: float = 0.05) -> Outcome:
    """Execute ``ctx.call`` with budget, abort, cancellation and lease enforcement."""
    call = ctx.call
    start_tick = ctx.clock.igt_ticks()
    t0 = time.monotonic()
    ctx.bus.publish(
        SkillStarted(
            call_id=call.call_id,
            skill=call.skill,
            params=call.params,
            issued_by=call.issued_by.value,
            tick_budget=call.tick_budget,
        )
    )
    task: asyncio.Task[Outcome] = asyncio.create_task(skill.run(ctx), name=f"skill:{call.skill}")
    override: tuple[OutcomeStatus, str, str] | None = None
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=poll_interval_s)
            if task in done:
                break
            if not ctx.body.lease_active:
                override = (OutcomeStatus.CANCELLED, "core.preempted", "body lease revoked")
            elif ctx.cancel.cancelled:
                r = ctx.cancel.reason if ctx.cancel.reason and reason_registered(ctx.cancel.reason) else "core.cancelled"
                override = (OutcomeStatus.CANCELLED, r, f"cancelled ({ctx.cancel.reason})")
            elif ctx.clock.igt_ticks() - start_tick > call.tick_budget:
                override = (OutcomeStatus.FAILED, "core.timeout", f"tick budget {call.tick_budget} exceeded")
            else:
                view = ctx.views.latest()
                for spec in call.abort_conditions:
                    if ctx.predicates.evaluate(spec, view).effective:
                        override = (OutcomeStatus.CANCELLED, "core.aborted", f"abort condition {spec.name} {spec.args}")
                        break
            if override is not None:
                task.cancel()
                try:
                    await task
                except BaseException:  # noqa: BLE001 - the skill's own cancellation path
                    pass
                break
        if override is not None:
            status, reason, detail = override
            outcome = Outcome(call_id=call.call_id, skill=call.skill, status=status, reason=reason, detail=detail)
        else:
            try:
                outcome = task.result()
                if not isinstance(outcome, Outcome) or outcome.call_id != call.call_id:
                    outcome = Outcome.failed(call, "core.exception", "skill returned a foreign or non-Outcome result")
            except NotConfigured as exc:
                outcome = Outcome.unavailable(call, exc)
            except BodyLockLost as exc:
                outcome = Outcome.cancelled(call, "core.preempted", str(exc))
            except WorldPausedError as exc:
                outcome = Outcome.failed(call, "core.world_paused", str(exc))
            except InputDenied as exc:
                outcome = Outcome.failed(call, "core.input_denied", str(exc))
            except ValidationError as exc:
                outcome = Outcome.failed(call, "core.exception", f"invalid outcome/evidence: {exc.errors()[0]['msg']}")
            except asyncio.CancelledError:
                outcome = Outcome.cancelled(call, "core.cancelled", "skill task cancelled")
            except Exception as exc:  # noqa: BLE001
                log.exception("skill %s raised", call.skill)
                outcome = Outcome.failed(call, "core.exception", repr(exc))
    except asyncio.CancelledError:
        task.cancel()
        try:
            await task
        except BaseException:  # noqa: BLE001
            pass
        raise
    finally:
        if not task.done():
            task.cancel()
        if ctx.body.lease_active:  # after preemption the new owner holds the keys; never release theirs
            try:
                await ctx.body.release_all()
            except Exception:  # noqa: BLE001
                log.exception("release_all failed after %s", call.skill)
    if outcome.ticks_used is None or outcome.wall_ms is None:
        outcome = outcome.model_copy(
            update={
                "ticks_used": outcome.ticks_used if outcome.ticks_used is not None else ctx.clock.igt_ticks() - start_tick,
                "wall_ms": outcome.wall_ms if outcome.wall_ms is not None else (time.monotonic() - t0) * 1000.0,
            }
        )
    ctx.bus.publish(
        SkillFinished(
            call_id=call.call_id,
            skill=call.skill,
            status=outcome.status.value,
            reason=outcome.reason,
            ticks_used=outcome.ticks_used,
            evidence_count=len(outcome.evidence),
        )
    )
    return outcome
