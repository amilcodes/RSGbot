"""The visuomotor policy contract (Track B, realtime tier).

A policy maps (frame, observation, instruction) to one action chunk of one or two ticks
(``rsg.core.latency.MAX_ACTION_CHUNK_TICKS``; three-action chunks cut JARVIS-VLA's success
from 0.67 to 0.20). It never pauses (Esc / F3+Esc are not in its action space) and never
sees privileged state: in a ruleset run the observation it gets is the pixel body's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from rsg.core.availability import HealthReport
from rsg.core.observation import Frame, Observation

from .actions import ActionChunk


@dataclass(frozen=True)
class PolicyInput:
    """What the policy sees for one step."""

    observation: Observation
    frame: Frame | None
    instruction: str  # the skill call rendered as text (skill name + params)
    step: int
    tick: int | None = None
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PolicyOutput:
    """One action chunk, plus an optional stop flag and diagnostics."""

    chunk: ActionChunk
    done: bool = False
    info: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class VisuomotorPolicy(Protocol):
    name: str
    needs_frames: bool

    def availability(self) -> HealthReport: ...

    async def reset(self, instruction: str) -> None: ...

    async def act(self, inp: PolicyInput) -> PolicyOutput: ...
