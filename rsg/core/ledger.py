"""Code-owned run memory: inventory ledger, coordinate book, milestone ledger.

Single-writer rule (documented per store in docs/MODULES.md):

    store               writer (holds the WriterKey)   proposers (no key)          readers
    InventoryLedger     rsg.worldmodel.WorldModel       skills (propose_delta)      everyone via WorldView
    CoordinateBook      rsg.worldmodel.WorldModel       skills, perception (propose) everyone via WorldView
    MilestoneLedger     rsg.supervisor                  -                           everyone via WorldView

* A skill's predicted ``LedgerDelta`` is only a proposal (UNVERIFIED). The WorldModel
  commits it when a perception read (hotbar, opened inventory, screen) confirms it, with
  evidence the run mode accepts. A full inventory read replaces the counts and
  supersedes older pending deltas.
* Unknown is explicit: before the first verified inventory read ``snapshot().known`` is
  False and counts are ``None``, never 0.
"""

import itertools
from enum import StrEnum
from typing import Any, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from .errors import EvidenceRequired, LedgerWriteForbidden
from .evidence import Evidence
from .items import ItemId
from .provenance import Provenance
from .ruleset import RunMode
from .stamp import Stamp
from .units import Dimension, Vec3


class WriterKey:
    """Identity token held by the single writer of a ledger. Compare by identity only."""

    __slots__ = ("owner",)

    def __init__(self, owner: str) -> None:
        self.owner = owner

    def __repr__(self) -> str:
        return f"WriterKey({self.owner!r})"


def _check_key(expected: WriterKey, got: object, store: str) -> None:
    if got is not expected:
        raise LedgerWriteForbidden(f"{store} may only be written by {expected.owner}")


def _check_evidence(mode: RunMode, evidence: Sequence[Evidence], what: str) -> None:
    if not evidence or not any(e.accepted_in(mode) for e in evidence):
        raise EvidenceRequired(f"{what} needs observational evidence accepted in mode {mode.value}")


# --- inventory -----------------------------------------------------------------------------------------------


class LedgerDelta(BaseModel):
    model_config = ConfigDict(frozen=True)

    item: ItemId
    variant: str | None = None
    delta: int
    reason: str
    call_id: str | None = None


class PendingStatus(StrEnum):
    UNVERIFIED = "unverified"
    COMMITTED = "committed"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class PendingDelta(BaseModel):
    model_config = ConfigDict(frozen=True)

    pending_id: str
    delta: LedgerDelta
    proposer: str
    proposed_at: Stamp
    status: PendingStatus = PendingStatus.UNVERIFIED
    resolution: str | None = None


class InventoryItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    item: ItemId
    variant: str | None = None
    count: int = Field(ge=0)
    verified_at: Stamp
    provenance: Provenance


class InventorySnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: tuple[InventoryItem, ...] = ()
    pending: tuple[PendingDelta, ...] = ()
    last_full_verify: Stamp | None = None
    known: bool = False

    def count(self, item: ItemId, variant: str | None = None, *, include_pending: bool = False) -> int | None:
        if not self.known:
            return None
        n = sum(i.count for i in self.items if i.item == item and i.variant == variant)
        if include_pending:
            n += sum(
                p.delta.delta
                for p in self.pending
                if p.status is PendingStatus.UNVERIFIED and p.delta.item == item and p.delta.variant == variant
            )
        return n

    def has(self, item: ItemId, n: int = 1, variant: str | None = None) -> bool | None:
        c = self.count(item, variant)
        return None if c is None else c >= n

    def counts(self) -> dict[tuple[ItemId, str | None], int]:
        out: dict[tuple[ItemId, str | None], int] = {}
        for i in self.items:
            out[(i.item, i.variant)] = out.get((i.item, i.variant), 0) + i.count
        return out


class InventoryLedger:
    def __init__(self, writer: WriterKey, mode: RunMode) -> None:
        self._writer = writer
        self._mode = mode
        self._items: dict[tuple[ItemId, str | None], InventoryItem] = {}
        self._pending: dict[str, PendingDelta] = {}
        self._ids = itertools.count(1)
        self._last_full: Stamp | None = None
        self._known = False

    # -- anyone ---------------------------------------------------------------------------------
    def propose_delta(self, delta: LedgerDelta, proposer: str, stamp: Stamp) -> str:
        pid = f"pd{next(self._ids)}"
        self._pending[pid] = PendingDelta(pending_id=pid, delta=delta, proposer=proposer, proposed_at=stamp)
        return pid

    # -- writer only ----------------------------------------------------------------------------
    def commit_full(
        self,
        counts: Mapping[tuple[ItemId, str | None], int],
        evidence: Sequence[Evidence],
        *,
        key: object,
        stamp: Stamp,
    ) -> None:
        """A complete inventory read (inventory screen opened). Replaces all counts."""
        _check_key(self._writer, key, "InventoryLedger")
        _check_evidence(self._mode, evidence, "a full inventory commit")
        prov = next(e.provenance for e in evidence if e.accepted_in(self._mode))
        self._items = {
            k: InventoryItem(item=k[0], variant=k[1], count=v, verified_at=stamp, provenance=prov)
            for k, v in counts.items()
            if v > 0
        }
        for pid, p in list(self._pending.items()):
            if p.status is PendingStatus.UNVERIFIED and (p.proposed_at.wall <= stamp.wall):
                self._pending[pid] = p.model_copy(
                    update={"status": PendingStatus.SUPERSEDED, "resolution": "full inventory read"}
                )
        self._last_full = stamp
        self._known = True

    def commit_partial(
        self,
        counts: Mapping[tuple[ItemId, str | None], int],
        evidence: Sequence[Evidence],
        *,
        key: object,
        stamp: Stamp,
        resolves: Iterable[str] = (),
    ) -> None:
        """A partial read (e.g. hotbar) confirming the listed item counts."""
        _check_key(self._writer, key, "InventoryLedger")
        _check_evidence(self._mode, evidence, "a partial inventory commit")
        if not self._known:
            raise EvidenceRequired("a partial read cannot establish the inventory; open the inventory first")
        prov = next(e.provenance for e in evidence if e.accepted_in(self._mode))
        for k, v in counts.items():
            if v > 0:
                self._items[k] = InventoryItem(item=k[0], variant=k[1], count=v, verified_at=stamp, provenance=prov)
            else:
                self._items.pop(k, None)
        for pid in resolves:
            p = self._pending.get(pid)
            if p is not None and p.status is PendingStatus.UNVERIFIED:
                self._pending[pid] = p.model_copy(update={"status": PendingStatus.COMMITTED, "resolution": "confirmed by read"})

    def reject(self, pending_id: str, reason: str, *, key: object) -> None:
        _check_key(self._writer, key, "InventoryLedger")
        p = self._pending.get(pending_id)
        if p is not None and p.status is PendingStatus.UNVERIFIED:
            self._pending[pending_id] = p.model_copy(update={"status": PendingStatus.REJECTED, "resolution": reason})

    def snapshot(self) -> InventorySnapshot:
        return InventorySnapshot(
            items=tuple(self._items.values()),
            pending=tuple(self._pending.values()),
            last_full_verify=self._last_full,
            known=self._known,
        )


# --- coordinate book ------------------------------------------------------------------------------------------


class CoordKind(StrEnum):
    WORLD_SPAWN = "world_spawn"
    OW_PORTAL = "ow_portal"
    NETHER_PORTAL = "nether_portal"
    BED_SPAWN = "bed_spawn"  # active respawn point (attrs: confirmed_by_message)
    SPARE_KIT_CHEST = "spare_kit_chest"
    BANK_CHEST = "bank_chest"  # attrs: sealed, contents, near_respawn
    VILLAGE = "village"
    SHIPWRECK = "shipwreck"
    BURIED_TREASURE = "buried_treasure"
    RUINED_PORTAL = "ruined_portal"
    LAVA_POOL = "lava_pool"
    CAVE_LAVA = "cave_lava"
    BASTION = "bastion"  # attrs: bastion_type (bridge|housing|treasure|stables|unknown)
    FORTRESS = "fortress"
    BLAZE_SPAWNER = "blaze_spawner"
    WARPED_FOREST = "warped_forest"
    STRONGHOLD_ESTIMATE = "stronghold_estimate"  # attrs: sigma, method
    STRONGHOLD_ENTRANCE = "stronghold_entrance"
    PORTAL_ROOM = "portal_room"
    EYE_THROW = "eye_throw"  # attrs: yaw, behaviour, outcome
    DEATH_POINT = "death_point"  # attrs: cause, items_lost, despawn_deadline_tick
    WAYPOINT = "waypoint"
    HAZARD = "hazard"


class EntryStatus(StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    RETIRED = "retired"


class CoordEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    entry_id: str
    kind: CoordKind
    dimension: Dimension
    pos: Vec3
    confidence: float = Field(ge=0.0, le=1.0)
    provenance: Provenance
    stamp: Stamp
    proposer: str
    status: EntryStatus = EntryStatus.PROPOSED
    attrs: dict[str, Any] = Field(default_factory=dict)


class CoordinateBookSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    entries: tuple[CoordEntry, ...] = ()

    def query(
        self, kind: CoordKind | None = None, dimension: Dimension | None = None, *, include_proposed: bool = False
    ) -> list[CoordEntry]:
        ok = {EntryStatus.ACCEPTED} | ({EntryStatus.PROPOSED} if include_proposed else set())
        return [
            e
            for e in self.entries
            if e.status in ok and (kind is None or e.kind is kind) and (dimension is None or e.dimension is dimension)
        ]

    def latest(self, kind: CoordKind, dimension: Dimension | None = None) -> CoordEntry | None:
        es = self.query(kind, dimension)
        return max(es, key=lambda e: e.stamp.wall) if es else None

    def nearest(self, kind: CoordKind, pos: Vec3, dimension: Dimension) -> CoordEntry | None:
        es = self.query(kind, dimension)
        return min(es, key=lambda e: e.pos.horizontal_distance(pos)) if es else None


class CoordinateBook:
    def __init__(self, writer: WriterKey, mode: RunMode) -> None:
        self._writer = writer
        self._mode = mode
        self._entries: dict[str, CoordEntry] = {}
        self._ids = itertools.count(1)

    def _new_id(self, kind: CoordKind) -> str:
        return f"{kind.value}-{next(self._ids)}"

    def propose(
        self,
        kind: CoordKind,
        dimension: Dimension,
        pos: Vec3,
        *,
        confidence: float,
        provenance: Provenance,
        stamp: Stamp,
        proposer: str,
        attrs: Mapping[str, Any] | None = None,
    ) -> str:
        eid = self._new_id(kind)
        self._entries[eid] = CoordEntry(
            entry_id=eid,
            kind=kind,
            dimension=dimension,
            pos=pos,
            confidence=confidence,
            provenance=provenance,
            stamp=stamp,
            proposer=proposer,
            attrs=dict(attrs or {}),
        )
        return eid

    def accept(self, entry_id: str, *, key: object) -> None:
        _check_key(self._writer, key, "CoordinateBook")
        e = self._entries[entry_id]
        self._entries[entry_id] = e.model_copy(update={"status": EntryStatus.ACCEPTED})

    def add(
        self,
        kind: CoordKind,
        dimension: Dimension,
        pos: Vec3,
        *,
        key: object,
        confidence: float,
        provenance: Provenance,
        stamp: Stamp,
        attrs: Mapping[str, Any] | None = None,
    ) -> str:
        _check_key(self._writer, key, "CoordinateBook")
        eid = self.propose(
            kind, dimension, pos, confidence=confidence, provenance=provenance, stamp=stamp, proposer=self._writer.owner, attrs=attrs
        )
        self.accept(eid, key=key)
        return eid

    def update_attrs(self, entry_id: str, attrs: Mapping[str, Any], *, key: object) -> None:
        _check_key(self._writer, key, "CoordinateBook")
        e = self._entries[entry_id]
        self._entries[entry_id] = e.model_copy(update={"attrs": {**e.attrs, **attrs}})

    def retire(self, entry_id: str, reason: str, *, key: object) -> None:
        _check_key(self._writer, key, "CoordinateBook")
        e = self._entries[entry_id]
        self._entries[entry_id] = e.model_copy(
            update={"status": EntryStatus.RETIRED, "attrs": {**e.attrs, "retired_reason": reason}}
        )

    def snapshot(self) -> CoordinateBookSnapshot:
        return CoordinateBookSnapshot(entries=tuple(self._entries.values()))


# --- milestones ------------------------------------------------------------------------------------------------


class MilestoneRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    milestone_id: str
    phase: str
    reached_at: Stamp
    evidence: tuple[Evidence, ...]


class MilestoneSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    records: tuple[MilestoneRecord, ...] = ()

    def reached(self, milestone_id: str) -> bool:
        return any(r.milestone_id == milestone_id for r in self.records)

    def ids(self) -> list[str]:
        return [r.milestone_id for r in self.records]


class MilestoneLedger:
    def __init__(self, writer: WriterKey, mode: RunMode) -> None:
        self._writer = writer
        self._mode = mode
        self._records: list[MilestoneRecord] = []

    def record(self, milestone_id: str, phase: str, evidence: Sequence[Evidence], *, key: object, stamp: Stamp) -> MilestoneRecord:
        _check_key(self._writer, key, "MilestoneLedger")
        _check_evidence(self._mode, evidence, f"milestone {milestone_id!r}")
        rec = MilestoneRecord(milestone_id=milestone_id, phase=phase, reached_at=stamp, evidence=tuple(evidence))
        self._records.append(rec)
        return rec

    def reached(self, milestone_id: str) -> bool:
        return any(r.milestone_id == milestone_id for r in self._records)

    def snapshot(self) -> MilestoneSnapshot:
        return MilestoneSnapshot(records=tuple(self._records))
