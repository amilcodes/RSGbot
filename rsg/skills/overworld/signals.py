"""The ``survival.pillar`` signal and the coordinate-book reads of the Overworld skills.

**``survival.pillar``** (``rsg.gates.signals.PillarStand``: ``standing_on_top``,
``height_blocks``, ``built_before_engagement``) is what ``gate.golem.pillar_first`` reads before
it lets a skill tagged ``attack_golem`` (``overworld.kill_golem``) be offered. Skills cannot
write WorldView extras, so ``overworld.golem_pillar`` publishes ``overworld.pillar_built`` and
:class:`PillarTracker` turns it into the extras reading for whoever builds the view (the same
producer path as ``ShelterTracker``; see the core change request in
docs/modules/skills_overworld.md). The reading is CALCULATED (the pillar's verified placements
fused with the live F3 position), exists only while the feet cell is the pillar's top cell in the
pillar's dimension, and ends with ``overworld.pillar_left``. The view's position and dimension
must be *observed* (:func:`observed_value`: status OK, a provenance the run mode accepts as
observational evidence); a stale, low-confidence, dead-reckoned or assumed position yields no
reading at all, so a guess can never open the gate. The reading's confidence never exceeds the
position's, and it carries the position's stamp.

**Coordinate-book reads**: structure records (village, shipwreck, buried treasure, ruined
portal) with their attrs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rsg.core.events import Event, EventBus
from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus
from rsg.core.observation import Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode, evidence_allowed
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.core.worldview import WorldView

from .events import PillarBuilt, PillarLeft
from .triage import MERGE_RADIUS

EXTRA_PILLAR = "survival.pillar"
"""Same key as ``rsg.gates.signals.EXTRA_PILLAR`` (the gates' signal contract)."""
TRACKER_SOURCE = "overworld.pillar_tracker"


@dataclass
class _Pillar:
    event: PillarBuilt
    left: bool = False


def observed_value(reading: Reading[Any], mode: RunMode) -> Any | None:
    """The reading's value only when it is a fresh observation: status OK (not stale, not low
    confidence) and a provenance ``mode`` accepts as observational evidence (pixels, or SIM
    offline); derived values (dead-reckoned, calculated, assumed, ledger) return None."""
    if reading.status is not ReadingStatus.OK or reading.value is None:
        return None
    if not evidence_allowed(mode, reading.provenance):
        return None
    return reading.value


class PillarTracker:
    """Turns the verified fight pillar into the ``survival.pillar`` reading."""

    def __init__(self) -> None:
        self._pillar: _Pillar | None = None

    def attach(self, bus: EventBus) -> None:
        bus.subscribe(self.on_event)

    def on_event(self, event: Event) -> None:
        if isinstance(event, PillarBuilt):
            self._pillar = _Pillar(event)
        elif isinstance(event, PillarLeft) and self._pillar is not None and tuple(event.top) == tuple(self._pillar.event.top):
            self._pillar.left = True

    def pillar(self, feet: Vec3 | None, dimension: Dimension | None, *, stamp: Stamp | None = None, now_tick: int | None = None, confidence: float = 0.95) -> Reading[Any] | None:
        """The reading for an *observed* feet position and dimension (callers pass only
        observed values; :meth:`reading_for` checks them)."""
        p = self._pillar
        if p is None or p.left or feet is None or dimension is None or p.event.dimension != dimension.value:
            return None
        b = feet.block()
        on_top = (b.x, b.y, b.z) == tuple(p.event.top)
        payload = {"standing_on_top": on_top, "height_blocks": float(p.event.height_blocks), "built_before_engagement": p.event.built_before_engagement}
        return Reading.ok(payload, provenance=Provenance.CALCULATED, stamp=stamp or Stamp(tick=now_tick), source=TRACKER_SOURCE, confidence=min(0.95, confidence))

    def reading_for(self, view: WorldView) -> Reading[Any] | None:
        """The reading for a view builder: None unless the view's position and dimension are
        fresh observations (see :func:`observed_value`)."""
        feet = observed_value(view.position, view.mode)
        dim = observed_value(view.dimension, view.mode)
        if feet is None or dim is None:
            return None
        return self.pillar(feet, dim, stamp=view.position.stamp, confidence=min(view.position.confidence, view.dimension.confidence))


STRUCTURE_KINDS: dict[str, CoordKind] = {
    "village": CoordKind.VILLAGE,
    "shipwreck": CoordKind.SHIPWRECK,
    "buried_treasure": CoordKind.BURIED_TREASURE,
    "ruined_portal": CoordKind.RUINED_PORTAL,
    "lava_pool": CoordKind.LAVA_POOL,
}


def looted_positions(view: WorldView, kind: str, dimension: Dimension = Dimension.OVERWORLD) -> list[Vec3]:
    """Where a structure of ``kind`` was looted: every record (any status: the world model
    retires a re-proposal near an accepted record as a duplicate, but the entry and its attrs
    stay in the book) whose attrs say ``looted``."""
    ck = STRUCTURE_KINDS[kind]
    return [e.pos for e in view.coords.entries if e.kind is ck and e.dimension is dimension and e.attrs.get("looted")]


def structure_records(view: WorldView, kind: str, dimension: Dimension = Dimension.OVERWORLD) -> list[CoordEntry]:
    """Live records of a structure kind (accepted or proposed) that were not looted yet: a
    record within the kind's merge radius of a looted one is the same structure (until
    ``CoordinateBook.propose_update`` lets the looter mark the original record; core change
    request 2). Nearest-first is up to the caller."""
    ck = STRUCTURE_KINDS[kind]
    looted = looted_positions(view, kind, dimension)
    radius = MERGE_RADIUS.get(kind, 16.0)
    return [
        e
        for e in view.coords.query(ck, dimension, include_proposed=True)
        if e.status is not EntryStatus.RETIRED and not e.attrs.get("looted") and not any(e.pos.horizontal_distance(q) <= radius for q in looted)
    ]


def nearest_record(view: WorldView, kind: str, here: Vec3) -> CoordEntry | None:
    recs = structure_records(view, kind)
    return min(recs, key=lambda e: e.pos.horizontal_distance(here)) if recs else None


__all__ = ["EXTRA_PILLAR", "PillarTracker", "STRUCTURE_KINDS", "looted_positions", "nearest_record", "observed_value", "structure_records"]
