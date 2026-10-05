"""The ``portal.frame_cell`` signal and the coordinate-book reads of the portal set piece.

**``portal.frame_cell``** (``rsg.gates.signals.FrameCell``: ``water_in_or_beside``,
``water_only_below``) is what ``gate.portal.water_before_lava`` reads before it lets a skill
tagged ``place_lava_frame_cell`` (``portal.cast``) be offered. Skills cannot write WorldView
extras (only the WorldModel builds views), so the casting skills publish every water check as
a ``portal.frame_cell_checked`` event and :class:`FrameCellTracker` turns the latest one into
the extras reading for whoever builds the view (the same producer path as the survival
module's ``ShelterTracker``; see the core change request in docs/modules/skills_overworld.md).
The reading is LEDGER-derived (the gates accept LEDGER for this key), exists only in the
dimension of the check (the view's dimension must be a fresh observation: status OK and an
observational provenance for the run mode), expires ``max_age_ticks`` after it, and is
withdrawn as soon as the target cell is cast (``portal.cell_cast``) because the next target has
not been checked. A failed cast publishes a withdrawing check (``water_in_or_beside`` False)
after clearing its water, so the gate closes; ``portal.prepare_pool`` on the recorded frame
re-opens it for the retry (a resumed staging or a water-only check).

**Coordinate-book reads**: the lava pool record (``LAVA_POOL`` / ``CAVE_LAVA`` with the
``cells`` attr) and the planned frame (a ``WAYPOINT`` with ``purpose: portal_frame``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rsg.core.events import Event, EventBus
from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus
from rsg.core.observation import Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension
from rsg.core.worldview import WorldView

from ..overworld.signals import observed_value
from .events import CellCast, FrameCellChecked

EXTRA_FRAME_CELL = "portal.frame_cell"
"""Same key as ``rsg.gates.signals.EXTRA_FRAME_CELL`` (the gates' signal contract)."""
TRACKER_SOURCE = "portal.frame_cell_tracker"
FRAME_WAYPOINT_PURPOSE = "portal_frame"


@dataclass
class _Check:
    event: FrameCellChecked
    cast: bool = False


class FrameCellTracker:
    """Turns the latest water check around the next lava target into the ``portal.frame_cell`` reading."""

    def __init__(self, *, max_age_ticks: int = 1200) -> None:
        self.max_age_ticks = max_age_ticks
        self._last: _Check | None = None

    def attach(self, bus: EventBus) -> None:
        bus.subscribe(self.on_event)

    def on_event(self, event: Event) -> None:
        if isinstance(event, FrameCellChecked):
            self._last = _Check(event)
        elif isinstance(event, CellCast) and self._last is not None and tuple(event.target) == tuple(self._last.event.target):
            self._last.cast = True

    def frame_cell(self, dimension: Dimension | None, now_tick: int | None, *, stamp: Stamp | None = None, confidence: float = 0.95) -> Reading[Any] | None:
        """The reading for the current dimension and tick (None when no fresh, uncast check exists)."""
        c = self._last
        if c is None or c.cast or dimension is None or now_tick is None:
            return None
        if c.event.dimension != dimension.value:
            return None
        if c.event.tick is not None and now_tick - c.event.tick > self.max_age_ticks:
            return None
        payload = {"water_in_or_beside": c.event.water_in_or_beside, "water_only_below": c.event.water_only_below}
        return Reading.ok(payload, provenance=Provenance.LEDGER, stamp=stamp or Stamp(tick=now_tick), source=TRACKER_SOURCE, confidence=min(0.95, confidence))

    def reading_for(self, view: WorldView) -> Reading[Any] | None:
        """Convenience for a view builder: the reading for the view's dimension and tick (None
        unless the dimension is a fresh observation)."""
        dim = observed_value(view.dimension, view.mode)
        if dim is None:
            return None
        return self.frame_cell(dim, view.clock.igt_ticks, stamp=view.stamp, confidence=view.dimension.confidence)


# --- coordinate-book reads ------------------------------------------------------------------------------------------


def _live(e: CoordEntry) -> bool:
    return e.status is not EntryStatus.RETIRED


def lava_records(view: WorldView, dimension: Dimension = Dimension.OVERWORLD) -> list[CoordEntry]:
    """Recorded lava pools and cave lava (accepted or proposed), newest first."""
    out = [e for e in view.coords.query(None, dimension, include_proposed=True) if e.kind in (CoordKind.LAVA_POOL, CoordKind.CAVE_LAVA) and _live(e)]
    return sorted(out, key=lambda e: e.stamp.wall, reverse=True)


def record_cells(e: CoordEntry) -> list[BlockPos]:
    """The lava cells stored in a pool record's ``cells`` attr (``[[x, y, z], ...]``)."""
    raw = e.attrs.get("cells")
    out: list[BlockPos] = []
    if isinstance(raw, (list, tuple)):
        for c in raw:
            if isinstance(c, (list, tuple)) and len(c) == 3:
                out.append(BlockPos(int(c[0]), int(c[1]), int(c[2])))
    return out


def frame_records(view: WorldView, dimension: Dimension = Dimension.OVERWORLD) -> list[CoordEntry]:
    """Planned frames (``WAYPOINT`` with ``purpose: portal_frame``), newest first."""
    out = [
        e
        for e in view.coords.query(CoordKind.WAYPOINT, dimension, include_proposed=True)
        if e.attrs.get("purpose") == FRAME_WAYPOINT_PURPOSE and _live(e)
    ]
    return sorted(out, key=lambda e: e.stamp.wall, reverse=True)


__all__ = ["EXTRA_FRAME_CELL", "FRAME_WAYPOINT_PURPOSE", "FrameCellTracker", "frame_records", "lava_records", "record_cells"]
