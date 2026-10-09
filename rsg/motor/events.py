"""Motor events (namespaced ``motor.*``): what the primitives report on the bus besides their results."""

from typing import ClassVar

from rsg.core.events import Event

__all__ = ["MotorSafetyWarning"]


class MotorSafetyWarning(Event):
    """A primitive refusal that went ahead as a warning (``MotorConfig.safety == "minimal"``): the reason it would
    have stopped with under ``standard``, and why. Also carried in the skill's outcome detail."""

    kind: ClassVar[str] = "motor.safety_warning"
    reason: str
    detail: str = ""
    skill: str | None = None
