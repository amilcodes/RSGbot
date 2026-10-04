"""Typed events of the validation world (namespaced ``validation.*`` kinds)."""

from __future__ import annotations

from typing import Any, ClassVar

from rsg.core.events import Event


class ValidationScenarioStarted(Event):
    kind: ClassVar[str] = "validation.scenario_started"
    validation_id: str
    scenario: str
    driver: str
    run_id: str


class ValidationScenarioFinished(Event):
    kind: ClassVar[str] = "validation.scenario_finished"
    validation_id: str
    scenario: str
    run_ids: tuple[str, ...]
    passed: bool | None
    decisions: dict[str, str]
    status: str = "completed"
    detail: str = ""


class ValidationOverlayWritten(Event):
    kind: ClassVar[str] = "validation.overlay_written"
    validation_id: str
    path: str
    fact_ids: tuple[str, ...]
    statuses: dict[str, str]


class SetPieceTrialFinished(Event):
    kind: ClassVar[str] = "validation.set_piece_trial"
    set_piece: str
    trial: int
    attempts: int
    passed: bool | None
    detail: dict[str, Any] = {}


class RecoveryDrillFinished(Event):
    kind: ClassVar[str] = "validation.recovery_drill"
    drill: str
    trial: int
    attempts: int
    passed: bool | None
    detail: dict[str, Any] = {}
