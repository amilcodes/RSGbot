"""ScriptedPolicy: a deterministic policy that replays given chunks (tests, ablations, the
"no learned policy" arm of the realtime comparison). It is a real policy, not a placeholder:
it computes nothing it does not have and says so in ``availability``."""

from __future__ import annotations

from typing import Iterable

from rsg.core.availability import Availability, HealthReport

from .actions import ActionChunk, PolicyAction
from .protocol import PolicyInput, PolicyOutput


class ScriptedPolicy:
    name = "scripted"

    def __init__(self, chunks: Iterable[ActionChunk | PolicyAction], *, needs_frames: bool = False, loop: bool = False) -> None:
        self.chunks = [c if isinstance(c, ActionChunk) else ActionChunk.of(c) for c in chunks]
        if not self.chunks:
            raise ValueError("a scripted policy needs at least one chunk")
        self.needs_frames = needs_frames
        self.loop = loop
        self.calls: list[PolicyInput] = []
        self._i = 0

    def availability(self) -> HealthReport:
        return HealthReport(component="motor.policy.scripted", availability=Availability.AVAILABLE, detail=f"{len(self.chunks)} scripted chunks")

    async def reset(self, instruction: str) -> None:
        self._i = 0

    async def act(self, inp: PolicyInput) -> PolicyOutput:
        self.calls.append(inp)
        chunk = self.chunks[self._i % len(self.chunks)]
        self._i += 1
        done = not self.loop and self._i >= len(self.chunks)
        return PolicyOutput(chunk=chunk, done=done)
