"""Signals the survival module produces and the coordinate-book reads it relies on.

**``survival.enclosure``** (the gates' ``Enclosure`` payload plus ``interior_width_blocks``,
read by INV-F, the dusk predicate, the enderman-cell exception and the piglin chest rule).
Skills cannot write WorldView extras (only the WorldModel builds views), so the shelters a
skill verified are published as ``survival.shelter_built`` / ``survival.shelter_opened``
events and :class:`ShelterTracker` turns them into the extras reading for whoever builds the
view (see the core change request in docs/modules/skills_survival.md). The reading is
CALCULATED (fused geometry from verified placements and F3 probes), exists only while the
player's feet cell is inside a verified, unopened interior, and expires
``enclosure_max_age_ticks`` after the verification.

**Coordinate-book reads**: the active respawn point (latest message-confirmed BED_SPAWN),
portals and their links, bank and spare-kit chests with their M06 ``contents`` labels.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rsg.core.events import Event, EventBus
from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus
from rsg.core.observation import Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.core.worldview import WorldView

from .events import ShelterBuilt, ShelterOpened
from .items import ItemKey, from_labels

EXTRA_ENCLOSURE = "survival.enclosure"
"""Same key as ``rsg.gates.signals.EXTRA_ENCLOSURE`` (the gates' signal contract)."""
TRACKER_SOURCE = "survival.shelter_tracker"


@dataclass
class _Shelter:
    event: ShelterBuilt
    open: bool = False

    @property
    def dimension(self) -> str:
        return self.event.dimension

    def contains(self, cell: BlockPos) -> bool:
        lo, hi = self.event.interior_min, self.event.interior_max
        return lo[0] <= cell.x <= hi[0] and lo[1] <= cell.y <= hi[1] and lo[2] <= cell.z <= hi[2]

    def payload(self) -> dict[str, Any]:
        e = self.event
        return {
            "walled_in": e.walled_in and not self.open,
            "roofed": e.roofed,
            "interior_height_blocks": float(e.interior_height_blocks),
            "wall_thickness_blocks": int(e.wall_thickness_blocks),
            "interior_width_blocks": float(e.interior_width_blocks),
        }


class ShelterTracker:
    """Turns verified shelters into the ``survival.enclosure`` extras reading."""

    def __init__(self, *, max_age_ticks: int = 2400) -> None:
        self.max_age_ticks = max_age_ticks
        self._shelters: list[_Shelter] = []

    def attach(self, bus: EventBus) -> None:
        bus.subscribe(self.on_event)

    def on_event(self, event: Event) -> None:
        if isinstance(event, ShelterBuilt):
            self._shelters = [s for s in self._shelters if not (s.event.center == event.center and s.dimension == event.dimension)]
            self._shelters.append(_Shelter(event))
        elif isinstance(event, ShelterOpened):
            for s in self._shelters:
                if s.event.center == event.center and s.dimension == event.dimension:
                    s.open = True

    def enclosure(self, feet: Vec3 | None, dimension: Dimension | None, now_tick: int | None, *, stamp: Stamp | None = None) -> Reading[Any] | None:
        """The enclosure reading for a player at ``feet`` in ``dimension`` (None when not in a shelter or unknown)."""
        if feet is None or dimension is None or now_tick is None:
            return None
        cell = feet.block()
        for s in reversed(self._shelters):
            if s.dimension != dimension.value or not s.contains(cell):
                continue
            age = now_tick - (s.event.verified_tick if s.event.verified_tick is not None else now_tick)
            if age > self.max_age_ticks:
                return None
            return Reading.ok(s.payload(), provenance=Provenance.CALCULATED, stamp=stamp or Stamp(tick=now_tick), source=TRACKER_SOURCE, confidence=0.95)
        return None

    def reading_for(self, view: WorldView) -> Reading[Any] | None:
        """Convenience for a view builder: the reading for the view's position, dimension and tick."""
        pos = view.position.value_or_none()
        dim = view.dimension.value_or_none()
        return self.enclosure(pos, dim, view.clock.igt_ticks, stamp=view.stamp)


# --- coordinate-book reads ---------------------------------------------------------------------------------------


def accepted(view: WorldView, kind: CoordKind, dimension: Dimension | None = None) -> list[CoordEntry]:
    return view.coords.query(kind, dimension)


def active_respawn(view: WorldView) -> CoordEntry | None:
    """Latest message-confirmed BED_SPAWN that is not flagged inactive (the gates' and INV-A's notion)."""
    beds = [e for e in accepted(view, CoordKind.BED_SPAWN) if e.attrs.get("confirmed_by_message") is True and e.attrs.get("active", True) is not False]
    return max(beds, key=lambda e: e.stamp.wall) if beds else None


def destroyed(e: CoordEntry) -> bool:
    if e.attrs.get("destroyed") is True or e.attrs.get("intact") is False:
        return True
    reason = e.attrs.get("retired_reason")
    return e.status is EntryStatus.RETIRED and isinstance(reason, str) and "destroy" in reason.lower()


def chest_contents(e: CoordEntry) -> dict[ItemKey, int] | None:
    raw = e.attrs.get("contents")
    return from_labels(raw) if isinstance(raw, dict) else None


def chest_entries(view: WorldView, *kinds: CoordKind) -> list[CoordEntry]:
    """Bank / spare-kit chest entries, including destroyed ones (retired with a 'destroyed' reason)."""
    out = []
    for e in view.coords.entries:
        if e.kind not in kinds or e.status is EntryStatus.PROPOSED:
            continue
        if e.status is EntryStatus.RETIRED and not destroyed(e):
            continue
        out.append(e)
    return out


def portal_pair(view: WorldView, near: Vec3 | None = None) -> tuple[CoordEntry | None, CoordEntry | None]:
    """The (Overworld portal, Nether portal) pair to use: linked entries, nearest ``near`` first."""
    ows = accepted(view, CoordKind.OW_PORTAL, Dimension.OVERWORLD)
    nps = accepted(view, CoordKind.NETHER_PORTAL, Dimension.NETHER)
    if not ows and not nps:
        return None, None
    ow = min(ows, key=lambda e: e.pos.horizontal_distance(near)) if ows and near is not None else (ows[-1] if ows else None)
    np_: CoordEntry | None = None
    if ow is not None:
        link = ow.attrs.get("linked_entry_id")
        np_ = next((e for e in nps if e.entry_id == link), None)
        if np_ is None:
            np_ = next((e for e in nps if e.attrs.get("linked_entry_id") == ow.entry_id), None)
        if np_ is None and nps:
            target = Vec3(ow.pos.x / 8.0, ow.pos.y, ow.pos.z / 8.0)
            np_ = min(nps, key=lambda e: e.pos.horizontal_distance(target))
    elif nps:
        np_ = nps[-1]
    return ow, np_
