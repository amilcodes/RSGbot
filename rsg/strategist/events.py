"""Strategist events (namespaced kinds, registered with the core event table at import).

Core events cover the rest: ``StrategistCalled`` (one per call, with tokens, latency and
status), ``DirectiveDropped`` (stale or rejected), ``NotConfiguredEncountered`` and
``LessonCandidateWritten``.
"""

from __future__ import annotations

from typing import Any, ClassVar

from rsg.core.events import Event


class StrategistToolCalled(Event):
    """One calculator / knowledge tool call made by the model (numbers come from code)."""

    kind: ClassVar[str] = "strategist.tool_called"
    tool: str
    arguments: dict[str, Any]
    is_error: bool
    fact_ids_used: list[str] = []
    latency_ms: float = 0.0
    error: str = ""


class StrategistContextAssembled(Event):
    """What went into one strategist context (sizes per section and what was trimmed)."""

    kind: ClassVar[str] = "strategist.context_assembled"
    trigger: str
    stage_epoch: int
    view_seq: int
    token_estimate: int
    section_tokens: dict[str, int]
    lesson_ids: list[str] = []
    fact_ids: list[str] = []
    trimmed: list[str] = []


class StrategistOutputRejected(Event):
    """A model answer that failed directive validation (rejected and counted, never repaired)."""

    kind: ClassVar[str] = "strategist.output_rejected"
    reason: str
    detail: str
    model_id: str | None = None
    stage_epoch: int | None = None


class StrategistLoopError(Event):
    """The strategist's own machinery failed during a call (state read, assembly, think pause,
    delivery bookkeeping ...). The call is recorded as UNAVAILABLE and the loop keeps running."""

    kind: ClassVar[str] = "strategist.loop_error"
    step: str  # state | assemble | think | consult | conclude | loop
    error: str
    trigger: str | None = None
    call_index: int | None = None


class StrategistDeliveryFailed(Event):
    """A valid directive could not be handed to the supervisor (the directive sink raised)."""

    kind: ClassVar[str] = "strategist.delivery_failed"
    directive_id: str
    call_index: int
    error: str


__all__ = [
    "StrategistContextAssembled",
    "StrategistDeliveryFailed",
    "StrategistLoopError",
    "StrategistOutputRejected",
    "StrategistToolCalled",
]
