"""Shell events (namespaced ``shell.*`` kinds) published on the run's EventBus."""

from typing import ClassVar

from rsg.core.events import Event


class InputAborted(Event):
    """An event batch was aborted (focus lost, window gone, exception) and held keys released."""

    kind: ClassVar[str] = "shell.input_aborted"
    reason: str
    released: list[str]
    batch: str | None = None


class KeyHoldWatchdog(Event):
    """The max-key-hold watchdog released keys nobody re-asserted within ``input.max_key_hold_s``."""

    kind: ClassVar[str] = "shell.hold_watchdog"
    keys: list[str]
    held_s: float


class InputRefused(Event):
    """A key press was refused by the physical denylist (logged; the caller gets InputDenied)."""

    kind: ClassVar[str] = "shell.input_refused"
    key: str
    reason: str


__all__ = ["InputAborted", "InputRefused", "KeyHoldWatchdog"]
