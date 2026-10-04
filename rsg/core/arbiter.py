"""Tactic arbiter interface (layer 3, optional).

The arbiter turns the directive plus the gated option set into ONE skill call at a time
(name, params such as a bearing / coordinate / screen target, tick budget, abort
conditions). Cadence 2-10 Hz, latency budget < 250 ms.

Implementations (rsg.arbiter):
    CodedScheduler   DEFAULT. Coded priority scheduler.
    JevArbiter       TypeSafe hosted Jev (text-only, 70-500 ms, ~10% decision flips on identical
                     input). NotConfigured until an endpoint/key is set. Placeholder.
    OpenJevArbiter   self-hosted DiffusionGemma-as-Jev. NotConfigured until a server URL is set.
    RandomArbiter    seeded uniform choice over offered options: the ablation baseline.

Evidence status (design report): a Jev-style chooser has been shown only as a mid-level
selector over gated scripted skills; its value over a coded scheduler or a random
selector is unproven, hence the built-in ablation. A Jev-style model never sits at the
motor base.
"""

from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from .availability import HealthReport
from .directive import Directive
from .errors import ContractViolation
from .gates import OptionSet
from .outcome import SkillCall
from .worldview import WorldView

ARBITER_LATENCY_BUDGET_MS = 250.0
ARBITER_CADENCE_HZ = (2.0, 10.0)


class ArbiterKind(StrEnum):
    CODED = "coded"
    JEV_HOSTED = "jev_hosted"
    OPENJEV = "openjev"
    RANDOM = "random"


class ArbiterStatus(StrEnum):
    OK = "ok"
    NO_OPTION = "no_option"  # nothing offered / nothing worth doing
    UNAVAILABLE = "unavailable"  # NotConfigured / endpoint down -> supervisor falls back to CodedScheduler
    INVALID = "invalid"  # model answer not among offered options (rejected and counted)


class ArbiterDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: ArbiterStatus
    arbiter: ArbiterKind
    call: SkillCall | None = None
    chosen: str | None = None
    option_set_id: str | None = None
    latency_ms: float = 0.0
    model_id: str | None = None
    probabilities: dict[str, float] | None = None
    rationale: str | None = Field(default=None, max_length=500)


@runtime_checkable
class Arbiter(Protocol):
    kind: ArbiterKind

    async def choose(self, view: WorldView, directive: Directive | None, options: OptionSet) -> ArbiterDecision: ...

    def availability(self) -> HealthReport: ...


def validate_decision(decision: ArbiterDecision, options: OptionSet) -> ArbiterDecision:
    """A decision may only pick an offered option; anything else is a contract violation."""
    if decision.call is not None:
        if not options.contains(decision.call.skill):
            raise ContractViolation(f"arbiter chose {decision.call.skill!r}, which was not offered")
        if decision.chosen is not None and decision.chosen != decision.call.skill:
            raise ContractViolation("decision.chosen and decision.call.skill disagree")
    return decision
