"""Action chunking: one model decision held for ``k`` game ticks.

VPT decides every tick (20 Hz) in MineRL, where the game waits for the model. When inference
is slower than a tick (the 2x models and STEVE-1 take 55-78 ms on this Mac) or when the pause
tier pauses between decisions, one decision has to cover ``k`` ticks. Held keys are held for
all ``k`` ticks; one-shot inputs (hotbar pick, drop, inventory, offhand swap) happen on the
first tick only; the camera delta is applied

* ``"first"`` (default): once, on the first tick. Turning is k times slower than the model
  intended but stays closed-loop (the next decision sees where the camera ended up);
* ``"spread"``: split evenly over the k ticks (same total, smoother);
* ``"repeat"``: every tick (k times the model's per-tick delta; can overshoot).

Chunks longer than one tick are a deviation from how the models were trained; JARVIS-VLA
measured 3-action chunks cutting success from 0.67 to 0.20, so ``k`` is a recorded experiment
parameter, not a free speed-up. :data:`rsg.core.latency.MAX_ACTION_CHUNK_TICKS` (2) still caps
the chunks handed to the generic ``PolicySkill``; the learned task skills step the world
themselves and accept up to :data:`MAX_HOLD_TICKS`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from rsg.core.latency import MAX_ACTION_CHUNK_TICKS
from rsg.motor.policy.actions import ActionChunk, PolicyAction

MAX_HOLD_TICKS = 10


@dataclass(frozen=True)
class ChunkConfig:
    ticks: int = 1
    camera: Literal["first", "spread", "repeat"] = "first"

    def __post_init__(self) -> None:
        if not 1 <= int(self.ticks) <= MAX_HOLD_TICKS:
            raise ValueError(f"chunk ticks must be 1..{MAX_HOLD_TICKS}, got {self.ticks}")
        if self.camera not in ("first", "spread", "repeat"):
            raise ValueError(f"unknown camera mode {self.camera!r}")


def expand(action: PolicyAction, cfg: ChunkConfig) -> list[PolicyAction]:
    """The per-tick actions one decision becomes."""
    k = int(cfg.ticks)
    if k == 1:
        return [action]
    rest = action.model_copy(update={"hotbar": None, "drop": False, "inventory": False, "swap_offhand": False})
    if cfg.camera == "repeat":
        return [action] + [rest] * (k - 1)
    if cfg.camera == "spread":
        cam = (action.d_yaw / k, action.d_pitch / k)
        return [action.model_copy(update={"camera": cam})] + [rest.model_copy(update={"camera": cam})] * (k - 1)
    still = rest.model_copy(update={"camera": (0.0, 0.0)})
    return [action] + [still] * (k - 1)


def as_policy_chunk(action: PolicyAction, cfg: ChunkConfig) -> ActionChunk:
    """The first ``min(k, 2)`` ticks as an ActionChunk for the generic 20 Hz ``PolicySkill``."""
    ticks = expand(action, ChunkConfig(ticks=min(int(cfg.ticks), MAX_ACTION_CHUNK_TICKS), camera=cfg.camera))
    return ActionChunk(actions=tuple(ticks))
