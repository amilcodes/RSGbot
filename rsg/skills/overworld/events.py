"""Namespaced events of the Overworld skills (``overworld.*`` kinds).

They record what the decision tree saw and did (the survey's sightings and triage, structure
loot, the golem pillar, kit crafting, the descent) and feed
:class:`~rsg.skills.overworld.signals.PillarTracker`, which turns ``overworld.pillar_built`` /
``overworld.pillar_left`` into the ``survival.pillar`` signal ``gate.golem.pillar_first``
reads. Payloads are plain types (the event log is JSONL).
"""

from __future__ import annotations

from typing import Any, ClassVar

from rsg.core.events import Event

Triple = tuple[int, int, int]


class SurveyDone(Event):
    """The spawn survey finished: what was seen and the triage's ranked starts."""

    kind: ClassVar[str] = "overworld.survey_done"
    skill: str
    sightings: list[dict[str, object]]
    ranked: list[dict[str, object]]
    looked_s: float
    pillared: int = 0


class StructureLooted(Event):
    """Chests of a structure were opened and the wanted loot taken (screen-verified counts)."""

    kind: ClassVar[str] = "overworld.structure_looted"
    skill: str
    structure: str
    chests: int
    taken: dict[str, int]


class PillarBuilt(Event):
    """The player pillared up for a fight; ``top`` is the feet cell on the pillar."""

    kind: ClassVar[str] = "overworld.pillar_built"
    skill: str
    dimension: str
    top: Triple
    height_blocks: int
    built_before_engagement: bool
    purpose: str = "golem"
    tick: int | None = None


class PillarLeft(Event):
    """The player stepped off (or broke) the pillar."""

    kind: ClassVar[str] = "overworld.pillar_left"
    skill: str
    dimension: str
    top: Triple


class KitCrafted(Event):
    """``overworld.craft_kit`` finished a pass: what was made and what is still missing."""

    kind: ClassVar[str] = "overworld.kit_crafted"
    skill: str
    made: dict[str, int]
    missing: dict[str, int]


class DescentDone(Event):
    """``overworld.staircase_down`` reached (or stopped short of) its level."""

    kind: ClassVar[str] = "overworld.descent_done"
    skill: str
    feet_y: int
    target_y: int
    ores: dict[str, int]
    stopped: str | None = None
    stop_detail: str | None = None  # the motor stop's detail (an aim failure's error and gain, the cell it hit)
    stop_data: dict[str, Any] = {}  # the motor stop's diagnostic data, JSON scalars only


__all__ = ["DescentDone", "KitCrafted", "PillarBuilt", "PillarLeft", "StructureLooted", "SurveyDone"]
