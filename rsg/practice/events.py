"""Run events published by the practice client (kinds under the ``practice.`` namespace).

These go on the process's :class:`~rsg.core.events.EventBus` (VALIDATION, TEACHER and
TRAINING processes), so every privileged session, every detection of the mod and every
finished in-game experiment is in the run log.
"""

from __future__ import annotations

from typing import ClassVar

from rsg.core.events import Event


class PracticeSessionOpened(Event):
    kind: ClassVar[str] = "practice.session_opened"
    session: str
    mod_version: str | None = None
    minecraft_version: str | None = None
    role: str
    granted: list[str]
    gate_read: str | None = None
    gate_mutate: str | None = None
    gate_tick: str | None = None


class PracticeSessionClosed(Event):
    kind: ClassVar[str] = "practice.session_closed"
    session: str | None
    reason: str


class PracticeModDetected(Event):
    """The detector found the rsg-practice mod (or its markers) in a game directory or world."""

    kind: ClassVar[str] = "practice.mod_detected"
    location: str
    blocking: list[str]
    warnings: list[str]


class PracticeExperimentFinished(Event):
    """An in-game experiment finished (``practice_run_id`` is the mod's ``vr-...`` id;
    ``run_id`` is the event bus's own run)."""

    kind: ClassVar[str] = "practice.experiment_finished"
    practice_run_id: str
    experiment: str
    validation_id: str | None = None
    verdict: str | None = None
    result_path: str | None = None
    samples: int = 0


class PracticeScenarioFinished(Event):
    """A practice scenario finished (``practice_run_id`` is the mod's ``sc-...`` id)."""

    kind: ClassVar[str] = "practice.scenario_finished"
    practice_run_id: str
    scenario: str
    outcome: str | None = None
