"""Track B: the realtime visuomotor policy runtime.

* :mod:`.actions`   per-tick action schema and the VPT-style codec (shared with training);
* :mod:`.protocol`  ``VisuomotorPolicy``, ``PolicyInput``, ``PolicyOutput``;
* :mod:`.vpt`       ``VptPolicy`` (``@placeholder``: NotConfigured without weights and torch);
* :mod:`.scripted`  ``ScriptedPolicy`` (deterministic replay for tests and ablations);
* :mod:`.runtime`   ``PolicySkill``: 20 Hz loop, 1-2 tick chunks, MOTOR_INFERENCE and
  MOTOR_E2E latency, safe idle on the 200 ms alarm.
"""

from __future__ import annotations

from typing import Any

from rsg.core.config import Settings

from .actions import NULL_ACTION, SHARED_CODEC, ActionChunk, ActionSpace, CameraQuantizer, PolicyAction
from .protocol import PolicyInput, PolicyOutput, VisuomotorPolicy
from .runtime import PolicySkill
from .scripted import ScriptedPolicy
from .vpt import VptPolicy


def build_policy(settings: Settings | None = None, **kw: Any) -> VptPolicy:
    """The configured learned policy (raises ``NotConfigured`` on ``load()`` until enabled)."""
    return VptPolicy(settings, **kw)


__all__ = [
    "NULL_ACTION",
    "SHARED_CODEC",
    "ActionChunk",
    "ActionSpace",
    "CameraQuantizer",
    "PolicyAction",
    "PolicyInput",
    "PolicyOutput",
    "PolicySkill",
    "ScriptedPolicy",
    "VisuomotorPolicy",
    "VptPolicy",
    "build_policy",
]
