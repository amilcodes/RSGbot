"""Namespaced events of the portal set piece (``portal.*`` kinds).

They are the run log's record of the cast (lava found, frame planned, every water check and
every cell cast, the portal lit) and the input of
:class:`~rsg.skills.portal.signals.FrameCellTracker`, which turns ``portal.frame_cell_checked``
into the ``portal.frame_cell`` signal ``gate.portal.water_before_lava`` reads. Payloads are
plain types (the event log is JSONL).
"""

from __future__ import annotations

from typing import ClassVar

from rsg.core.events import Event

Triple = tuple[int, int, int]


class LavaFound(Event):
    """Lava cells were seen and recorded (a surface pool or cave lava)."""

    kind: ClassVar[str] = "portal.lava_found"
    skill: str
    dimension: str
    cells: int
    center: tuple[float, float, float]
    cave: bool = False


class FramePlanned(Event):
    """A frame site passed its probes; ``plan`` is :meth:`FramePlan.describe`."""

    kind: ClassVar[str] = "portal.frame_planned"
    skill: str
    plan: dict[str, object]
    lava_cells: int


class FrameCellChecked(Event):
    """Water around a lava target cell was read (the ``portal.frame_cell`` signal's source)."""

    kind: ClassVar[str] = "portal.frame_cell_checked"
    skill: str
    dimension: str
    target: Triple
    contact: Triple | None
    water_in_or_beside: bool
    water_only_below: bool
    tick: int | None = None


class CellCast(Event):
    """A lava pour into a frame cell and what perception read in the cell afterwards."""

    kind: ClassVar[str] = "portal.cell_cast"
    skill: str
    label: str
    target: Triple
    result: str  # block id read in the cell (obsidian, cobblestone, ...) or "lava"
    attempt: int
    ticks_water_alive: int | None = None


class PortalLit(Event):
    """The frame lit: a portal block, detection or ambient sound was read after the fire."""

    kind: ClassVar[str] = "portal.lit"
    skill: str
    dimension: str
    interior: Triple
    frame_origin: Triple
    evidence: str


__all__ = ["CellCast", "FrameCellChecked", "FramePlanned", "LavaFound", "PortalLit"]
