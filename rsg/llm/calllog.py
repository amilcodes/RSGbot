"""One event per model call, whatever the role: what the user reads to see the reasoning.

Every model role publishes :class:`ModelCallRecord` on the run's bus after each call (answered
or not): the strategist (``rsg.strategist.scheduler``), the skill picker
(``rsg.arbiter.llm_arbiter``) and the vision spotter. The live segment harness writes them to
``model_calls.jsonl`` and the human-readable ``decisions.md`` of every attempt.
"""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import Field

from rsg.core.events import Event


class ModelCallRecord(Event):
    """One model call: role, model, latency, tokens, what it decided and why."""

    kind: ClassVar[str] = "llm.model_call"
    role: str  # strategist | arbiter | vision
    provider: str | None = None
    model: str | None = None
    trigger: str = ""  # why the model was asked (strategist trigger, arbiter cadence, spotter query)
    outcome: str = ""  # ok / accepted / invalid / timeout / provider_error / usage_limit ...
    decision: str = ""  # one line: the chosen skill, the directive summary, the selected targets
    rationale: str | None = None  # the model's own one-paragraph reason (logged, never fed back as data)
    latency_ms: float = 0.0
    tokens_in: int | None = None
    tokens_out: int | None = None
    cache_read_tokens: int | None = None
    images: int = 0
    detail: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)


__all__ = ["ModelCallRecord"]
