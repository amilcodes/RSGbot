"""Coordinate-book writes: portals, world spawn, bed spawn, eye throws, proposals, chests.

Everything recorded here is anchored to an F3 fix (or to a reading taken with one), and
every entry carries the provenance of the reading it came from.

* Portals: a fix in a new dimension with no death in between is a portal transit. The
  last fix in the old dimension and the first fix in the new one become the linked
  portal pair (Overworld/Nether), or the portal room plus the End arrival point.
  Entries within ``portal_merge_radius_blocks`` of a known portal are re-used.
* Bed spawn: recorded only when the respawn message is read
  (``confirmed_by_message=True``). Position, best first: a pending BED_SPAWN proposal
  near the player, the F3 targeted block if it is a bed or respawn anchor, the player's
  own fix (lower confidence). A newer bed spawn retires the older one; the "no home
  bed" message retires it. When the message is read but no position is available, the
  active bed spawn is retired anyway ("respawn point moved; new position unknown") and
  an F3 fix within ``bed_late_fix_max_ticks`` places the new one. The same message read
  again while the active bed was confirmed within the chat lifetime (and no newer bed
  was proposed) is the same message, not a new click.
* Proposals (skills, perception): accepted when F3-anchored, i.e. an F3 fix in the same
  dimension within ``proposal_anchor_window_ticks`` of the proposal, and, for local
  kinds, the proposed position within ``proposal_local_radius_blocks`` of that fix.
  Remote kinds (structures, estimates) need only the anchoring fix. Duplicates merge;
  singleton kinds supersede.
"""

import math
from typing import Any, Callable, Mapping

from rsg.core.events import Event, LedgerCommitted, RespawnPointSet
from rsg.core.ledger import CoordEntry, CoordinateBook, CoordKind, EntryStatus
from rsg.core.observation import EyeThrow, F3Readout, Reading
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode, provenance_allowed
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3

from .config import SINGLETON_KINDS, WORLDMODEL_ONLY_KINDS, WorldModelConfig
from .events import PortalRecorded, ProposalResolved
from .freshness import age_ticks
from .inventory import ContainerContents, key_label
from .reckoning import Fix, FixHistory

PORTAL_PAIRS: dict[tuple[Dimension, Dimension], tuple[CoordKind, CoordKind]] = {
    (Dimension.OVERWORLD, Dimension.NETHER): (CoordKind.OW_PORTAL, CoordKind.NETHER_PORTAL),
    (Dimension.NETHER, Dimension.OVERWORLD): (CoordKind.NETHER_PORTAL, CoordKind.OW_PORTAL),
}

BED_BLOCK_SUFFIX = "_bed"
RESPAWN_ANCHOR_ID = "minecraft:respawn_anchor"
CHEST_KINDS = (CoordKind.BANK_CHEST, CoordKind.SPARE_KIT_CHEST)


def _vec(p: Vec3) -> tuple[float, float, float]:
    return (p.x, p.y, p.z)


def _close(a: Vec3, b: Vec3, radius: float) -> bool:
    return a.horizontal_distance(b) <= radius and abs(a.y - b.y) <= radius + 3.0


class CoordKeeper:
    """All CoordinateBook writes of the world model go through here."""

    def __init__(
        self,
        book: CoordinateBook,
        key: object,
        mode: RunMode,
        config: WorldModelConfig,
        history: FixHistory,
        publish: Callable[[Event], Any],
    ) -> None:
        self._book = book
        self._key = key
        self._mode = mode
        self._cfg = config
        self._history = history
        self._publish = publish
        self._eyes: dict[int, tuple[str, dict[str, Any], bool]] = {}  # throw_id -> (entry_id, attrs, pos_from_reading)
        self.world_spawn_recorded = False
        self.pending_bed: tuple[Stamp, str] | None = None
        """(message stamp, key) of a respawn message read without a usable position."""

    # -- low-level ----------------------------------------------------------------------------------
    def entries(self) -> tuple[CoordEntry, ...]:
        return self._book.snapshot().entries

    def accepted(self, kind: CoordKind, dimension: Dimension | None = None) -> list[CoordEntry]:
        return self._book.snapshot().query(kind, dimension)

    def add(self, kind: CoordKind, dim: Dimension, pos: Vec3, *, confidence: float, provenance: Provenance, stamp: Stamp, attrs: Mapping[str, Any]) -> str:
        eid = self._book.add(
            kind, dim, pos, key=self._key, confidence=max(0.0, min(1.0, confidence)), provenance=provenance, stamp=stamp, attrs=dict(attrs)
        )
        self._publish(LedgerCommitted(ledger="coords", detail=f"added {eid} ({kind.value}) at {pos.x:.1f} {pos.y:.1f} {pos.z:.1f}"))
        return eid

    def update_attrs(self, entry_id: str, attrs: Mapping[str, Any]) -> None:
        self._book.update_attrs(entry_id, attrs, key=self._key)

    def retire(self, entry_id: str, reason: str) -> None:
        self._book.retire(entry_id, reason, key=self._key)
        self._publish(LedgerCommitted(ledger="coords", detail=f"retired {entry_id}: {reason}"))

    def _nearest_accepted(self, kinds: tuple[CoordKind, ...], dim: Dimension, pos: Vec3, radius: float) -> CoordEntry | None:
        best: CoordEntry | None = None
        best_d = math.inf
        for e in self.entries():
            if e.status is not EntryStatus.ACCEPTED or e.kind not in kinds or e.dimension is not dim:
                continue
            if not _close(e.pos, pos, radius):
                continue
            d = e.pos.horizontal_distance(pos)
            if d < best_d:
                best, best_d = e, d
        return best

    # -- world spawn ----------------------------------------------------------------------------------
    def maybe_record_world_spawn(self, fix: Fix) -> str | None:
        """The first Overworld fix right after world load approximates the world spawn."""
        if self.world_spawn_recorded:
            return None
        if self.accepted(CoordKind.WORLD_SPAWN):
            self.world_spawn_recorded = True
            return None
        tick = fix.stamp.tick
        if fix.dimension is not Dimension.OVERWORLD or tick is None or tick > self._cfg.world_spawn_max_tick:
            self.world_spawn_recorded = True  # too late to tell; never guess
            return None
        self.world_spawn_recorded = True
        return self.add(
            CoordKind.WORLD_SPAWN, Dimension.OVERWORLD, fix.pos,
            confidence=fix.confidence, provenance=fix.provenance, stamp=fix.stamp,
            attrs={"approximate": True, "basis": "first fix after world load", "fix_tick": tick},
        )

    # -- portals ------------------------------------------------------------------------------------------
    def _upsert(self, kind: CoordKind, dim: Dimension, fix: Fix, confidence: float, radius: float, attrs: Mapping[str, Any]) -> tuple[str, bool]:
        existing = self._nearest_accepted((kind,), dim, fix.pos, radius)
        tick = fix.stamp.tick
        if existing is not None:
            self.update_attrs(existing.entry_id, {"uses": int(existing.attrs.get("uses", 1)) + 1, "last_used_tick": tick})
            return existing.entry_id, False
        eid = self.add(kind, dim, fix.pos, confidence=confidence, provenance=fix.provenance, stamp=fix.stamp,
                       attrs={"uses": 1, "last_used_tick": tick, **attrs})
        return eid, True

    def record_dimension_change(self, src: Fix, dst: Fix) -> list[str]:
        """Record the portal(s) used for a transit from ``src`` (last fix) to ``dst`` (first fix)."""
        assert src.dimension is not None and dst.dimension is not None
        gap = max(0.0, age_ticks(dst.stamp, src.stamp))
        stale = gap > self._cfg.portal_fix_max_age_ticks
        src_conf = src.confidence * (self._cfg.portal_stale_confidence if stale else 1.0)
        common = {"source": "dimension_change", "fix_gap_ticks": int(gap)}
        ids: list[str] = []
        pair = PORTAL_PAIRS.get((src.dimension, dst.dimension))
        if pair is not None:
            k_from, k_to = pair
            r = self._cfg.portal_merge_radius_blocks
            id_from, new_from = self._upsert(k_from, src.dimension, src, src_conf, r, common)
            id_to, new_to = self._upsert(k_to, dst.dimension, dst, dst.confidence, r, common)
            self.update_attrs(id_from, {"linked_entry_id": id_to})
            self.update_attrs(id_to, {"linked_entry_id": id_from})
            for eid, kind, fix, new, link in ((id_from, k_from, src, new_from, id_to), (id_to, k_to, dst, new_to, id_from)):
                self._publish(PortalRecorded(entry_id=eid, coord_kind=kind.value, dimension=fix.dimension.value if fix.dimension else "",
                                             position=_vec(fix.pos), linked_entry_id=link, new_entry=new))
            ids += [id_from, id_to]
        elif src.dimension is Dimension.OVERWORLD and dst.dimension is Dimension.END:
            r = self._cfg.merge_radius_for(CoordKind.PORTAL_ROOM)
            id_room, new_room = self._upsert(CoordKind.PORTAL_ROOM, Dimension.OVERWORLD, src, src_conf, r, {**common, "via": "end_portal"})
            id_arr, new_arr = self._upsert(CoordKind.WAYPOINT, Dimension.END, dst, dst.confidence, self._cfg.portal_merge_radius_blocks,
                                           {**common, "name": "end_arrival"})
            self.update_attrs(id_room, {"linked_entry_id": id_arr})
            self.update_attrs(id_arr, {"linked_entry_id": id_room})
            self._publish(PortalRecorded(entry_id=id_room, coord_kind=CoordKind.PORTAL_ROOM.value, dimension=Dimension.OVERWORLD.value,
                                         position=_vec(src.pos), linked_entry_id=id_arr, new_entry=new_room))
            ids += [id_room, id_arr]
        return ids

    # -- bed spawn ---------------------------------------------------------------------------------------
    def _repeat_of_active(self, now: Stamp, key: str) -> str | None:
        """The active bed's id if this message is the one that just confirmed it."""
        for e in self.accepted(CoordKind.BED_SPAWN):
            if e.attrs.get("message_key") != key or e.attrs.get("confirmed_tick") is None or now.tick is None:
                continue
            if now.tick - int(e.attrs["confirmed_tick"]) > self._cfg.chat_continuity_ticks:
                continue
            newer = [
                p for p in self.entries()
                if p.kind is CoordKind.BED_SPAWN and p.status is EntryStatus.PROPOSED and p.stamp.tick is not None
                and p.stamp.tick > int(e.attrs["confirmed_tick"])
            ]
            if not newer:
                return e.entry_id
        return None

    def respawn_point_set(self, now: Stamp, fix: Fix | None, f3: Reading[F3Readout] | None, message: Reading[Any], key: str) -> str | None:
        """The respawn message was read: record (or confirm) the bed spawn."""
        cfg = self._cfg
        repeat = self._repeat_of_active(now, key)
        if repeat is not None:
            return repeat  # the same on-screen message again (de-duplication missed it): not a new click
        chosen: str | None = None
        attrs: dict[str, Any] = {"confirmed_by_message": True, "confirmed_tick": now.tick, "message_key": key}
        # 1. a pending BED_SPAWN proposal near the player
        pending = [
            e for e in self.entries()
            if e.kind is CoordKind.BED_SPAWN and e.status is EntryStatus.PROPOSED
            and age_ticks(now, e.stamp) <= cfg.bed_proposal_max_age_ticks
            and provenance_allowed(self._mode, e.provenance) and e.provenance is not Provenance.ASSUMED
            and (fix is None or (e.dimension is fix.dimension and _close(e.pos, fix.pos, cfg.bed_reach_blocks)))
        ]
        if pending and fix is not None:
            best = max(pending, key=lambda e: e.stamp.wall)
            self._book.accept(best.entry_id, key=self._key)
            self.update_attrs(best.entry_id, {**attrs, "position_basis": "proposal"})
            chosen = best.entry_id
        else:
            tb = None
            f3v = f3.value if f3 is not None and f3.known else None
            if f3v is not None and f3v.targeted_block is not None and f3v.targeted_block_id is not None:
                bid = f3v.targeted_block_id
                if (bid.endswith(BED_BLOCK_SUFFIX) or bid == RESPAWN_ANCHOR_ID) and age_ticks(now, f3.stamp) <= cfg.bed_targeted_max_age_ticks:
                    tb = f3v.targeted_block
            dim = (f3v.dimension if f3v is not None else None) or (fix.dimension if fix is not None else None)
            if tb is not None and dim is not None and f3 is not None:
                chosen = self.add(CoordKind.BED_SPAWN, dim, Vec3(tb.x + 0.5, float(tb.y), tb.z + 0.5),
                                  confidence=f3.confidence, provenance=f3.provenance, stamp=now,
                                  attrs={**attrs, "position_basis": "targeted_block", "block_id": f3v.targeted_block_id if f3v else None})
            elif fix is not None and fix.dimension is not None:
                chosen = self.add(CoordKind.BED_SPAWN, fix.dimension, fix.pos,
                                  confidence=fix.confidence * cfg.bed_player_position_confidence, provenance=fix.provenance, stamp=now,
                                  attrs={**attrs, "position_basis": "player_position", "reach_blocks": cfg.bed_reach_blocks})
        position = None
        if chosen is not None:
            for e in self.entries():
                if e.kind is not CoordKind.BED_SPAWN or e.entry_id == chosen:
                    if e.entry_id == chosen:
                        position = _vec(e.pos)
                    continue
                if e.status is EntryStatus.ACCEPTED:
                    self.retire(e.entry_id, f"superseded by {chosen}")
                elif e.status is EntryStatus.PROPOSED:
                    self.retire(e.entry_id, f"superseded by {chosen}")
            self.pending_bed = None
        else:
            # The game says the respawn point moved, but not where: the old bed is no longer active.
            for e in self.accepted(CoordKind.BED_SPAWN):
                self.update_attrs(e.entry_id, {"active": False, "superseded_unknown": True})
                self.retire(e.entry_id, "respawn point moved; new position unknown")
            self.pending_bed = (now, key)
        self._publish(RespawnPointSet(position=position, confirmed_by_message=True))
        return chosen

    def resolve_pending_bed(self, fix: Fix) -> str | None:
        """Place a bed spawn whose message was read without a position, from a prompt F3 fix."""
        if self.pending_bed is None:
            return None
        msg_stamp, key = self.pending_bed
        gap = age_ticks(fix.stamp, msg_stamp)
        if gap < 0:
            return None
        self.pending_bed = None
        if gap > self._cfg.bed_late_fix_max_ticks or fix.dimension is None:
            return None
        eid = self.add(
            CoordKind.BED_SPAWN, fix.dimension, fix.pos,
            confidence=fix.confidence * self._cfg.bed_player_position_confidence * 0.5, provenance=fix.provenance, stamp=fix.stamp,
            attrs={"confirmed_by_message": True, "confirmed_tick": msg_stamp.tick, "message_key": key,
                   "position_basis": "player_position_late", "late_fix_ticks": int(gap), "reach_blocks": self._cfg.bed_reach_blocks},
        )
        self._publish(RespawnPointSet(position=_vec(fix.pos), confirmed_by_message=True))
        return eid

    def spawn_cleared(self, key: str) -> list[str]:
        """'No home bed' message: the respawn point is gone."""
        out = []
        for e in self.accepted(CoordKind.BED_SPAWN):
            self.retire(e.entry_id, f"spawn cleared ({key})")
            out.append(e.entry_id)
        return out

    # -- eye throws --------------------------------------------------------------------------------------
    def record_eye(self, reading: Reading[EyeThrow], fix: Fix | None, dimension: Dimension | None, now: Stamp) -> str | None:
        eye = reading.value
        if eye is None:
            return None
        if eye.thrown_from is not None:
            pos, from_reading = eye.thrown_from, True
        elif fix is not None and age_ticks(now, fix.stamp) <= self._cfg.eye_fix_max_age_ticks:
            pos, from_reading = fix.pos, False
        else:
            return None
        dim = dimension or (fix.dimension if fix is not None else None)
        if dim is None:
            return None
        attrs: dict[str, Any] = {
            "throw_id": eye.throw_id,
            "yaw": None if eye.aligned_facing is None else round(eye.aligned_facing.yaw, 3),
            "pitch": None if eye.aligned_facing is None else round(eye.aligned_facing.pitch, 3),
            "alignment_error_deg": eye.alignment_error_deg,
            "behaviour": eye.behaviour.value,
            "outcome": eye.outcome.value,
            "samples": len(eye.samples),
            "position_basis": "thrown_from" if from_reading else "last_fix",
        }
        known = self._eyes.get(eye.throw_id)
        if known is not None:
            eid, old_attrs, old_from_reading = known
            if from_reading and not old_from_reading:
                self.retire(eid, "repositioned: the eye track reported the throw position")
            else:
                if attrs != old_attrs:
                    self.update_attrs(eid, attrs)
                    self._eyes[eye.throw_id] = (eid, attrs, old_from_reading)
                return eid
        eid = self.add(CoordKind.EYE_THROW, dim, pos, confidence=reading.confidence, provenance=reading.provenance, stamp=reading.stamp, attrs=attrs)
        self._eyes[eye.throw_id] = (eid, attrs, from_reading)
        return eid

    # -- containers ------------------------------------------------------------------------------------
    def record_container(self, contents: ContainerContents, fix: Fix | None) -> str | None:
        """Attach a chest's read contents to the nearest known bank / spare-kit chest."""
        if fix is None or fix.dimension is None:
            return None
        e = self._nearest_accepted(CHEST_KINDS, fix.dimension, fix.pos, self._cfg.container_match_radius_blocks)
        if e is None:
            return None
        attrs = {
            "contents": {key_label(k): n for k, n in sorted(contents.counts.items(), key=lambda kv: (kv[0][0], kv[0][1] or ""))},
            "contents_complete": contents.complete,
            "contents_verified_tick": contents.stamp.tick,
            "contents_match": "nearest_known_chest",
        }
        if any(e.attrs.get(k) != v for k, v in attrs.items() if k != "contents_verified_tick"):
            self.update_attrs(e.entry_id, attrs)
        return e.entry_id

    # -- proposals --------------------------------------------------------------------------------------
    def review_proposals(self, now: Stamp) -> None:
        cfg = self._cfg
        for e in self.entries():
            if e.status is not EntryStatus.PROPOSED:
                continue
            if not provenance_allowed(self._mode, e.provenance):
                self._resolve(e, False, f"provenance {e.provenance.value} refused in mode {self._mode.value}")
                continue
            if e.provenance is Provenance.ASSUMED:
                self._resolve(e, False, "assumed position (a prediction, not an observation)")
                continue
            if e.kind in WORLDMODEL_ONLY_KINDS:
                self._resolve(e, False, f"{e.kind.value} is recorded by the world model from readings only")
                continue
            age = age_ticks(now, e.stamp)
            if e.kind is CoordKind.BED_SPAWN:
                if age > cfg.bed_proposal_max_age_ticks:
                    self._resolve(e, False, "respawn message not read")
                continue  # accepted only when the respawn message is read
            fix = self._history.nearest(e.stamp, cfg.proposal_anchor_window_ticks, e.dimension)
            if fix is None:
                if age > cfg.proposal_anchor_window_ticks:
                    self._resolve(e, False, "not F3-anchored: no fix in that dimension near the proposal time")
                continue
            if e.kind not in cfg.remote_kinds and not _close(e.pos, fix.pos, cfg.proposal_local_radius_blocks):
                self._resolve(e, False, f"too far ({e.pos.horizontal_distance(fix.pos):.1f} blocks) from the anchoring F3 fix")
                continue
            if e.kind in SINGLETON_KINDS:
                self._book.accept(e.entry_id, key=self._key)
                self.update_attrs(e.entry_id, {"anchor_fix_tick": fix.stamp.tick})
                for old in self.accepted(e.kind):
                    if old.entry_id != e.entry_id:
                        self.retire(old.entry_id, f"superseded by {e.entry_id}")
                self._announce(e, True, "accepted (supersedes older)")
                continue
            dup = self._nearest_accepted((e.kind,), e.dimension, e.pos, cfg.merge_radius_for(e.kind))
            if dup is not None:
                self.update_attrs(dup.entry_id, {"seen_count": int(dup.attrs.get("seen_count", 1)) + 1, "last_seen_tick": e.stamp.tick})
                self._resolve(e, False, f"duplicate_of:{dup.entry_id}")
                continue
            self._book.accept(e.entry_id, key=self._key)
            self.update_attrs(e.entry_id, {"anchor_fix_tick": fix.stamp.tick})
            self._announce(e, True, "accepted")

    def _resolve(self, e: CoordEntry, accepted: bool, reason: str) -> None:
        self.retire(e.entry_id, reason)
        self._announce(e, accepted, reason)

    def _announce(self, e: CoordEntry, accepted: bool, reason: str) -> None:
        self._publish(ProposalResolved(entry_id=e.entry_id, coord_kind=e.kind.value, accepted=accepted, reason=reason))
        if accepted:
            self._publish(LedgerCommitted(ledger="coords", detail=f"accepted {e.entry_id} ({e.kind.value}) from {e.proposer}"))
