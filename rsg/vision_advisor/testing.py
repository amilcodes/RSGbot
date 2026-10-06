"""Test doubles for the vision advisor (tests only; never used at run time).

* :class:`FakeVisionClient` - an :class:`~rsg.llm.base.LlmClient` answering image requests
  deterministically: a fixed reply, a list of replies, or a callback that computes the answer
  from the request (e.g. from the simulator's truth); it records every request and can raise.
* :class:`SyntheticFrames` - a :class:`~rsg.vision_advisor.frames.FrameProvider` that renders a
  plain synthetic frame (sky over ground) for any frame id, for bodies without frames (SimBody).
"""

from __future__ import annotations

import json
from typing import Any, Callable, Sequence

import numpy as np

from rsg.core.availability import Availability, HealthReport
from rsg.llm.base import LlmRequest, LlmResponse, RoundCallback, RoundUsage, StopKind, TokenUsage, ToolExecutor, report_round

from .types import Rect, VisionFrame

Reply = dict[str, Any] | str | BaseException | LlmResponse


class FakeVisionClient:
    provider = "fake_vision"

    def __init__(self, replies: Reply | Sequence[Reply] | Callable[[LlmRequest], Reply], *, model: str = "fake-vision-model", usage: TokenUsage | None = None) -> None:
        self.model = model
        self._fn = replies if callable(replies) and not isinstance(replies, (dict, str, BaseException)) else None
        self._list = [] if self._fn is not None else (list(replies) if isinstance(replies, (list, tuple)) else [replies])
        self.usage = usage or TokenUsage(input_tokens=900, output_tokens=120)
        self.requests: list[LlmRequest] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    async def complete(self, request: LlmRequest, execute_tool: ToolExecutor, *, on_round: RoundCallback | None = None) -> LlmResponse:
        self.requests.append(request)
        if self._fn is not None:
            r = self._fn(request)
        else:
            r = self._list[min(len(self.requests) - 1, len(self._list) - 1)]
        if isinstance(r, BaseException):
            raise r
        if isinstance(r, LlmResponse):
            return r
        report_round(on_round, RoundUsage(provider=self.provider, model_served=self.model, round=1, usage=self.usage))
        text = r if isinstance(r, str) else json.dumps(r)
        return LlmResponse(provider=self.provider, model_requested=self.model, model_served=self.model, text=text, stop=StopKind.END, usage=self.usage)

    def availability(self) -> HealthReport:
        return HealthReport(component="vision.fake", availability=Availability.AVAILABLE, detail="test double")


def synthetic_frame(width: int = 1280, height: int = 800, *, frame_id: int | None = 1) -> np.ndarray:
    """Sky over grass, BGR uint8."""
    img = np.zeros((height, width, 3), dtype=np.uint8)
    img[: height // 2] = (235, 180, 120)  # sky (BGR)
    img[height // 2 :] = (60, 140, 70)  # grass
    return img


class SyntheticFrames:
    """Frames for any capture id (SimBody captures carry no pixels). ``masks``: the HUD strip."""

    def __init__(self, width: int = 1280, height: int = 800, *, masks: Sequence[Rect] | None = None) -> None:
        self.width, self.height = width, height
        self.masks = tuple(masks) if masks is not None else ((int(width * 0.25), int(height * 0.88), int(width * 0.5), height - int(height * 0.88)),)
        self.served: list[int | None] = []
        self._next = 10_000

    def frame_for(self, frame_id: int | None) -> VisionFrame:
        if frame_id is None:
            self._next += 1
            frame_id = self._next
        self.served.append(frame_id)
        return VisionFrame(frame_id=frame_id, bgr=synthetic_frame(self.width, self.height), masks=self.masks)

    def from_frame(self, frame: Any) -> VisionFrame:
        """A frame stored by the instant survey sweep (``LastFrameProvider.from_frame``)."""
        return self.frame_for(getattr(frame, "frame_id", None))


def spot_answer(targets: Sequence[dict[str, Any]], scene: str = "test scene") -> dict[str, Any]:
    return {"scene": scene, "targets": [dict({"rationale": "test", "confidence": 0.9, "image": 0}, **t) for t in targets]}


__all__ = ["FakeVisionClient", "SyntheticFrames", "spot_answer", "synthetic_frame"]
