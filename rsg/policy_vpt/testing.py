"""Test doubles for the learned controller (no torch, no weights)."""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable, Sequence

import numpy as np

from rsg.core.observation import Frame
from rsg.motor.policy.actions import PolicyAction

from .decode import encode_factored
from .model import ModelSpec, StepOut


class FakeVptModel:
    """A :class:`~rsg.policy_vpt.model.PolicyModel` that replays scripted actions.

    ``script`` is a sequence of ``PolicyAction`` (encoded to VPT's factored layout, so the real
    decoder runs) or a callable ``(img, step) -> PolicyAction``. ``delay_s`` simulates
    inference time. Every input image is recorded in ``seen``.
    """

    name = "fake-vpt"

    def __init__(self, script: Sequence[PolicyAction] | Callable[[np.ndarray, int], PolicyAction], *, loop: bool = True, delay_s: float = 0.0) -> None:
        self.script = script
        self.loop = loop
        self.delay_s = float(delay_s)
        self.seen: list[np.ndarray] = []
        self.firsts: list[bool] = []
        self.goals: list[Any] = []
        self.resets = 0
        self._i = 0

    def reset(self) -> None:
        self.resets += 1
        self._i = 0

    def set_goal(self, embedding: Any) -> None:
        self.goals.append(None if embedding is None else np.asarray(embedding))

    def step(self, img: np.ndarray, *, first: bool) -> StepOut:
        assert img.shape == (128, 128, 3) and img.dtype == np.uint8
        self.seen.append(img)
        self.firsts.append(bool(first))
        if self.delay_s:
            time.sleep(self.delay_s)
        if callable(self.script):
            a = self.script(img, self._i)
        else:
            seq = list(self.script)
            idx = self._i % len(seq) if self.loop else min(self._i, len(seq) - 1)
            a = seq[idx]
        self._i += 1
        return StepOut(factored=encode_factored(a), info={"fake": True})


class StaticFrameSource:
    """``FrameSource`` returning the same BGR image (or a sequence) with increasing ids."""

    def __init__(self, images: Iterable[np.ndarray] | np.ndarray | None = None, *, size: tuple[int, int] = (320, 180)) -> None:
        if images is None:
            rng = np.random.default_rng(0)
            images = [rng.integers(0, 255, (size[1], size[0], 3), dtype=np.uint8)]
        elif isinstance(images, np.ndarray):
            images = [images]
        self.images = list(images)
        self.grabs = 0

    async def grab(self) -> Frame:
        img = self.images[self.grabs % len(self.images)]
        self.grabs += 1
        return Frame(frame_id=self.grabs, pixels=img, wall=time.monotonic(), source="test")


def fake_spec(kind: str = "vpt", **kw: Any) -> ModelSpec:
    from pathlib import Path  # noqa: PLC0415

    return ModelSpec(kind=kind, weights_file=Path("/nonexistent/fake.weights"), model_file=Path("/nonexistent/fake.model"), **kw)  # type: ignore[arg-type]
