"""World-model events (namespaced ``worldmodel.*`` kinds).

Core events used as-is: ``LedgerCommitted``, ``Death``, ``Respawned``,
``RespawnPointSet``, ``RulesetViolationAttempt``. The ones below add the world model's
own observations so the run log can be cross-checked post-run.
"""

from typing import ClassVar

from rsg.core.events import Event


class ReadingRefused(Event):
    """A reading's provenance is not allowed in the run mode; it was replaced by UNAVAILABLE."""

    kind: ClassVar[str] = "worldmodel.reading_refused"
    channel: str
    provenance: str
    mode: str


class DimensionChanged(Event):
    kind: ClassVar[str] = "worldmodel.dimension_changed"
    old: str | None
    new: str
    via: str  # "portal" | "respawn" | "unknown"


class PortalRecorded(Event):
    kind: ClassVar[str] = "worldmodel.portal_recorded"
    entry_id: str
    coord_kind: str
    dimension: str
    position: tuple[float, float, float]
    linked_entry_id: str | None = None
    new_entry: bool = True


class PositionJump(Event):
    """An F3 fix disagreed with dead reckoning beyond its bound (teleport, pearl or misread)."""

    kind: ClassVar[str] = "worldmodel.position_jump"
    distance: float
    bound: float
    confirmed: bool  # False when first seen (held as a candidate), True when a second fix agreed


class DeathItemsDespawned(Event):
    kind: ClassVar[str] = "worldmodel.death_items_despawned"
    entry_id: str
    loaded_ticks: int


class ProposalResolved(Event):
    kind: ClassVar[str] = "worldmodel.proposal_resolved"
    entry_id: str
    coord_kind: str
    accepted: bool
    reason: str


class PhaseSet(Event):
    kind: ClassVar[str] = "worldmodel.phase_set"
    phase: str | None
    stage_epoch: int
