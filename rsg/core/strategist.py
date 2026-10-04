"""Strategist interface (layer 4): asynchronous frontier-model guidance.

Context contract (~5K tokens, enforced by :class:`StrategistRequest`):
sections are rendered in :data:`CONTEXT_ORDER`, most stable first so the provider's
prefix cache hits (MCJev measured ~480 of 1,760 tokens cached when live content came
early):

    PROTOCOL         fixed protocol block (rules of engagement, directive schema)
    GOAL             top-level goal + next milestone, restated on EVERY call (invariant INV-G)
    PHASE_CARD       the current phase card (<= PHASE_CARD_MAX_TOKENS)
    LESSONS          <= 3 offline-confirmed lessons in scope (never run-loop candidates)
    ROLLING_SUMMARY  short rolling summary (no growing transcript)
    STATE_DIGEST     position, dimension, inventory ledger, milestone clock, health, hunger
    OPTIONS          the options the gates currently allow
    TRIGGER          why the strategist is being called now

At most :data:`MAX_MODULES_LOADED` focused knowledge modules are loaded at once. Game
text (chat, signs, books) appears only inside quoted data blocks (rsg.core.observation.GameText).

Cadence: triggered by events and deadlines plus every 10-30 s; 3-5 s per call; never
blocking (the world is paused while it thinks in the pause tier, and reflexes cover the
gap in the realtime tier). Output is parsed into a Directive; a directive for an earlier
stage epoch is dropped.
"""

from enum import IntEnum, StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .availability import HealthReport
from .directive import Directive
from .knowledge import estimate_tokens

CONTEXT_TOKEN_BUDGET = 5000
MAX_LESSONS_IN_CONTEXT = 3
MAX_MODULES_LOADED = 3
STRATEGIST_PERIOD_S = (10.0, 30.0)
STRATEGIST_CALL_BUDGET_S = (3.0, 5.0)

TOP_LEVEL_GOAL = (
    "Finish Minecraft Java 1.16.1 Random Seed Glitchless on this unseen seed without resets: "
    "kill the Ender Dragon and enter the exit portal, under the declared ruleset, safely first and fast second."
)


class ContextSection(IntEnum):
    PROTOCOL = 0
    GOAL = 1
    PHASE_CARD = 2
    LESSONS = 3
    ROLLING_SUMMARY = 4
    STATE_DIGEST = 5
    OPTIONS = 6
    TRIGGER = 7


CONTEXT_ORDER: tuple[ContextSection, ...] = tuple(ContextSection)
REQUIRED_SECTIONS = frozenset({ContextSection.PROTOCOL, ContextSection.GOAL, ContextSection.STATE_DIGEST, ContextSection.OPTIONS})


class StrategistTrigger(StrEnum):
    STARTUP = "startup"
    PERIODIC = "periodic"
    PHASE_CHANGED = "phase_changed"
    DEADLINE_EXPIRED = "deadline_expired"
    FALLBACK_TRIGGERED = "fallback_triggered"
    DEATH = "death"
    INVARIANT_VIOLATED = "invariant_violated"
    STALL = "stall"
    ALARM = "alarm"
    OPERATOR = "operator"


class StrategistRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    trigger: StrategistTrigger
    stage_epoch: int = Field(ge=0)
    view_seq: int = Field(ge=0)
    next_milestone: str
    sections: dict[ContextSection, str]
    token_budget: int = CONTEXT_TOKEN_BUDGET

    @model_validator(mode="after")
    def _contract(self) -> "StrategistRequest":
        missing = REQUIRED_SECTIONS - set(self.sections)
        if missing:
            raise ValueError(f"missing context sections: {sorted(s.name for s in missing)}")
        goal = self.sections[ContextSection.GOAL]
        if TOP_LEVEL_GOAL not in goal or self.next_milestone not in goal:
            raise ValueError("the GOAL section must restate the top-level goal and the next milestone")
        if self.token_estimate > self.token_budget:
            raise ValueError(f"context of ~{self.token_estimate} tokens exceeds the {self.token_budget}-token budget")
        return self

    def ordered_sections(self) -> list[tuple[ContextSection, str]]:
        return [(s, self.sections[s]) for s in CONTEXT_ORDER if s in self.sections]

    def render(self) -> str:
        return "\n\n".join(f"## {s.name}\n{text}" for s, text in self.ordered_sections())

    @property
    def token_estimate(self) -> int:
        return estimate_tokens(self.render())


class StrategistStatus(StrEnum):
    OK = "ok"
    UNAVAILABLE = "unavailable"  # NotConfigured (no key) or provider down
    INVALID = "invalid"  # output failed Directive validation (rejected, counted)
    STALE = "stale"  # stage changed while thinking (dropped)
    TIMEOUT = "timeout"


class StrategistResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: StrategistStatus
    directive: Directive | None = None
    model_id: str | None = None
    latency_s: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cached_tokens: int | None = None
    cost_usd: float | None = None
    error: str | None = None


@runtime_checkable
class Strategist(Protocol):
    async def consult(self, request: StrategistRequest) -> StrategistResult: ...

    def availability(self) -> HealthReport: ...
