"""Inventory tracking: a per-slot model behind the InventoryLedger commits.

Why a slot model
    A hotbar read shows 9 slots, not item totals: 14 pearls in the hotbar may sit beside
    16 more in the main inventory. Committing "14" would be wrong. The tracker keeps the
    contents of every player slot as last read (all of them after a full inventory read)
    and commits *totals computed from the slot model* for the keys whose visible slots
    changed. Main-inventory slots can only change unseen through item pickups that spill
    out of the hotbar; the next full read corrects that.

Rules
    * Full read: the player inventory screen with every player slot (armour, main,
      hotbar, offhand, the 2x2 crafting grid) and the cursor read with confidence ->
      ``commit_full`` (supersedes older pending deltas). With ``full_read_max_unread``, up to
      that many armour / main / hotbar / offhand slots may stay unread (``unread``): the
      counts are lower bounds by them. The grid and the cursor must always be read.
    * Partial read: the HUD hotbar/offhand, or the player grid of a chest, crafting
      table or furnace screen -> slot updates -> ``commit_partial`` for keys whose totals
      changed. Never before the first full read (the ledger refuses it too).
    * Keys with items "in flight" (on the cursor or in a crafting grid at the last full
      read) are not partially committed until the next full read, because where those
      items land on close is unknown.
    * Pending deltas proposed by skills are resolved by a read whose observed change of
      the key's total equals a prefix of the pending deltas (in proposal order), or by
      an observed, not yet explained change that already happened shortly before the
      proposal arrived.
    * Death: the 1.16.1 inventory drops on death (keepInventory is never used), so the
      death-screen reading commits an empty inventory; the dropped counts go on the
      death point.

Container slot ids are the 1.16.1 menu slot numbers (``ScreenState.slots`` keys), see
https://wiki.vg/index.php?title=Inventory&oldid=16681 (protocol 736).
"""

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from rsg.core.errors import EvidenceRequired
from rsg.core.events import Event, LedgerCommitted
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.items import ItemId, SlotReading, SlotState
from rsg.core.ledger import InventoryLedger, PendingStatus
from rsg.core.observation import HudState, Reading, ReadingStatus, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp

from .config import WorldModelConfig
from .freshness import age_ticks


ItemKey = tuple[ItemId, str | None]
PlayerSlot = str

HOTBAR_SLOTS: tuple[PlayerSlot, ...] = tuple(f"hotbar.{i}" for i in range(9))
MAIN_SLOTS: tuple[PlayerSlot, ...] = tuple(f"main.{i}" for i in range(9, 36))
ARMOR_SLOTS: tuple[PlayerSlot, ...] = ("armor.head", "armor.chest", "armor.legs", "armor.feet")
OFFHAND_SLOT: PlayerSlot = "offhand"
CRAFT_SLOTS: tuple[PlayerSlot, ...] = tuple(f"craft.{i}" for i in range(1, 5))
PERSISTENT_SLOTS: tuple[PlayerSlot, ...] = HOTBAR_SLOTS + MAIN_SLOTS + ARMOR_SLOTS + (OFFHAND_SLOT,)


def _range_map(first_container_slot: int, count: int, first_player: int, prefix: str) -> dict[int, PlayerSlot]:
    return {first_container_slot + i: f"{prefix}.{first_player + i}" for i in range(count)}


def _grid(main_start: int, hotbar_start: int) -> dict[int, PlayerSlot]:
    m = _range_map(main_start, 27, 9, "main")
    m.update(_range_map(hotbar_start, 9, 0, "hotbar"))
    return m


_INVENTORY_MAP: dict[int, PlayerSlot] = {
    1: "craft.1", 2: "craft.2", 3: "craft.3", 4: "craft.4",
    5: "armor.head", 6: "armor.chest", 7: "armor.legs", 8: "armor.feet",
    45: OFFHAND_SLOT,
}
_INVENTORY_MAP.update(_grid(9, 36))

SCREEN_PLAYER_SLOTS: dict[ScreenType, dict[int, PlayerSlot]] = {
    ScreenType.INVENTORY: _INVENTORY_MAP,
    ScreenType.CHEST_SMALL: _grid(27, 54),
    ScreenType.CHEST_LARGE: _grid(54, 81),
    ScreenType.CRAFTING_TABLE: _grid(10, 37),
    ScreenType.FURNACE: _grid(3, 30),
}
"""Menu slot id -> player slot, per screen (1.16.1 menu layouts)."""

CRAFT_GRID_SLOTS: dict[ScreenType, range] = {
    ScreenType.INVENTORY: range(0, 5),
    ScreenType.CRAFTING_TABLE: range(0, 10),
}
"""Crafting result + grid menu slots. Items there have left the player grid but return to
(possibly unseen) player slots when the screen closes: they are "in flight"."""

CONTAINER_OWN_SLOTS: dict[ScreenType, range] = {
    ScreenType.CHEST_SMALL: range(0, 27),
    ScreenType.CHEST_LARGE: range(0, 54),
}
"""Slots that belong to the opened container (chest contents)."""

FULL_READ_SLOTS: frozenset[PlayerSlot] = frozenset(PERSISTENT_SLOTS) | frozenset(CRAFT_SLOTS)


def key_label(key: ItemKey) -> str:
    """Compact item label: ``ender_pearl`` or ``potion[fire_resistance]``."""
    item, variant = key
    name = item.split(":", 1)[1] if item.startswith("minecraft:") else item
    return f"{name}[{variant}]" if variant else name


@dataclass(frozen=True)
class SlotContent:
    """Known content of a slot: ``key`` None means empty."""

    key: ItemKey | None
    count: int


EMPTY = SlotContent(None, 0)


def slot_content(r: SlotReading, min_conf: float) -> SlotContent | None:
    """Known content, or None when the slot is unknown / not confident enough."""
    if r.state is SlotState.UNKNOWN or r.confidence < min_conf:
        return None
    if r.state is SlotState.EMPTY or r.stack is None:
        return EMPTY
    return SlotContent(r.stack.key, r.stack.count)


@dataclass
class _Baseline:
    total: int | None


@dataclass
class _Change:
    """An observed total change not (yet) explained by a pending delta."""

    stamp: Stamp
    key: ItemKey
    delta: int
    evidence: Evidence


@dataclass(frozen=True)
class ContainerContents:
    screen: ScreenType
    counts: dict[ItemKey, int]
    stamp: Stamp
    provenance: Any
    complete: bool


class InventoryTracker:
    """Owns the ledger write path for inventory (holds the writer key via the WorldModel)."""

    def __init__(
        self,
        ledger: InventoryLedger,
        key: object,
        mode: RunMode,
        config: WorldModelConfig,
        publish: Callable[[Event], Any],
        *,
        pending_lookback_ticks: float = 200.0,
    ) -> None:
        self._ledger = ledger
        self._key = key
        self._mode = mode
        self._cfg = config
        self._publish = publish
        self._slots: dict[PlayerSlot, SlotContent] = {}
        self._floating: set[ItemKey] = set()
        self._baselines: dict[str, _Baseline] = {}
        self._changes: list[_Change] = []
        self._lookback = pending_lookback_ticks
        self.unread: tuple[PlayerSlot, ...] = ()  # slots the last full read could not read (config.full_read_max_unread)
        self.stats: dict[str, int] = {"full_commits": 0, "partial_commits": 0, "evidence_refused": 0, "resolved": 0}

    # -- queries -----------------------------------------------------------------------------------
    @property
    def known(self) -> bool:
        return self._ledger.snapshot().known

    def total(self, key: ItemKey) -> int:
        return sum(c.count for c in self._slots.values() if c.key == key)

    def slot(self, slot: PlayerSlot) -> SlotContent | None:
        return self._slots.get(slot)

    def totals(self) -> dict[ItemKey, int]:
        out: dict[ItemKey, int] = {}
        for c in self._slots.values():
            if c.key is not None and c.count > 0:
                out[c.key] = out.get(c.key, 0) + c.count
        return out

    # -- declared start inventory (practice segments) -----------------------------------------------
    def seed_declared(self, slots: Mapping[PlayerSlot, tuple[ItemKey, int] | None], evidence: Evidence, stamp: Stamp) -> dict[ItemKey, int]:
        """Establish the inventory from an operator-declared start kit (a practice segment's
        scenario kit, static data). It counts as a full read: every persistent slot not named is
        empty. Refused (``EvidenceRequired``) where the evidence's provenance is not accepted, so
        never in a ruleset run (declared state is not an observation there)."""
        unknown = [s for s in slots if s not in PERSISTENT_SLOTS]
        if unknown:
            raise ValueError(f"unknown player slots in the declared kit: {unknown}")
        contents: dict[PlayerSlot, SlotContent] = {}
        for s in PERSISTENT_SLOTS:
            v = slots.get(s)
            contents[s] = EMPTY if v is None or v[1] <= 0 else SlotContent(v[0], int(v[1]))
        counts: dict[ItemKey, int] = {}
        for c in contents.values():
            if c.key is not None:
                counts[c.key] = counts.get(c.key, 0) + c.count
        self._ledger.commit_full(counts, [evidence], key=self._key, stamp=stamp)
        self.stats["full_commits"] += 1
        self._slots = contents
        self._floating = set()
        self._changes.clear()
        self._publish(LedgerCommitted(ledger="inventory", detail=f"declared start kit ({len(counts)} kinds) from {evidence.source}"))
        return counts

    # -- pending bookkeeping -------------------------------------------------------------------------
    def note_pending(self, now: Stamp) -> None:
        """Record baselines for newly proposed deltas; resolve ones already explained by a read."""
        snap = self._ledger.snapshot()
        live = {p.pending_id for p in snap.pending if p.status is PendingStatus.UNVERIFIED}
        for pid in list(self._baselines):
            if pid not in live:
                del self._baselines[pid]
        self._changes = [c for c in self._changes if age_ticks(now, c.stamp) <= self._lookback]
        for p in snap.pending:
            if p.status is not PendingStatus.UNVERIFIED or p.pending_id in self._baselines:
                continue
            key = (p.delta.item, p.delta.variant)
            self._baselines[p.pending_id] = _Baseline(self.total(key) if snap.known else None)
            if not snap.known or key in self._floating:
                continue
            for ch in self._changes:
                if ch.key == key and ch.delta == p.delta.delta:
                    self._commit_partial({key: self.total(key)}, [ch.evidence], ch.stamp, [p.pending_id])
                    self._changes.remove(ch)
                    break

    # -- reads ----------------------------------------------------------------------------------------
    def observe(self, hud: Reading[HudState] | None, screen: Reading[ScreenState] | None) -> ContainerContents | None:
        """Apply this tick's FRESH hud / screen readings. Returns chest contents if a chest is open."""
        contents: ContainerContents | None = None
        if screen is not None and screen.known:
            st: ScreenState = screen.value
            if st.screen is ScreenType.INVENTORY and self._try_full(st, screen):
                pass
            elif st.screen in SCREEN_PLAYER_SLOTS:
                self._partial_from_screen(st, screen)
            if st.screen in CONTAINER_OWN_SLOTS:
                contents = self._container_contents(st, screen)
        if hud is not None and hud.known:
            self._partial_from_hud(hud.value, hud)
        return contents

    def _evidence(self, reading: Reading[Any], summary: str) -> Evidence:
        return Evidence(
            kind=EvidenceKind.INVENTORY_READ,
            provenance=reading.provenance,
            stamp=reading.stamp,
            source=reading.source,
            summary=summary[:200],
        )

    def _try_full(self, st: ScreenState, reading: Reading[ScreenState]) -> bool:
        mapping = SCREEN_PLAYER_SLOTS[ScreenType.INVENTORY]
        read: dict[PlayerSlot, SlotContent] = {}
        unread: list[PlayerSlot] = []
        for sid, pslot in mapping.items():
            r = st.slots.get(sid)
            c = None if r is None else slot_content(r, self._cfg.min_slot_confidence)
            if c is None:
                if pslot.startswith("craft."):
                    return False  # an unread grid slot is an item in flight: its total is unknown
                unread.append(pslot)
                continue
            read[pslot] = c
        if len(unread) > self._cfg.full_read_max_unread or set(read) | set(unread) != FULL_READ_SLOTS:
            return False
        cursor: SlotContent | None
        if st.cursor is None:
            if self._cfg.full_read_requires_cursor:
                return False
            cursor = EMPTY
        else:
            cursor = slot_content(st.cursor, self._cfg.min_slot_confidence)
            if cursor is None:
                return False
        counts: dict[ItemKey, int] = {}
        floating: set[ItemKey] = set()
        for pslot, c in list(read.items()) + [("cursor", cursor)]:
            if c.key is None:
                continue
            counts[c.key] = counts.get(c.key, 0) + c.count
            if pslot == "cursor" or pslot.startswith("craft."):
                floating.add(c.key)
        snap = self._ledger.snapshot()
        unchanged = (
            snap.known
            and snap.counts() == counts
            and floating == self._floating
            and not any(p.status is PendingStatus.UNVERIFIED for p in snap.pending)
        )
        unchanged = unchanged and tuple(unread) == self.unread
        if not unchanged:  # an inventory screen held open re-reads every tick; commit only news
            ev = self._evidence(reading, f"full inventory read: {len(counts)} item kinds" + (f"; {len(unread)} slots unread ({', '.join(unread)}): counts are lower bounds" if unread else ""))
            try:
                self._ledger.commit_full(counts, [ev], key=self._key, stamp=reading.stamp)
            except EvidenceRequired:
                self.stats["evidence_refused"] += 1
                return False
            self.stats["full_commits"] += 1
            self._publish(LedgerCommitted(ledger="inventory", detail=f"full read ({len(counts)} kinds) from {reading.source}" + (f"; unread {', '.join(unread)}" if unread else "")))
        self._slots = {s: read[s] for s in PERSISTENT_SLOTS if s in read}
        self.unread = tuple(unread)
        # Items in the crafting grid / on the cursor return to unknown slots on close: keep
        # them counted (the ledger has them) but block partial commits for those keys.
        for pslot in CRAFT_SLOTS:
            c = read[pslot]
            if c.key is not None:
                self._slots[pslot] = c
        if cursor.key is not None:
            self._slots["cursor"] = cursor
        self._floating = floating
        self._changes.clear()
        return True

    def _apply_slots(self, updates: Mapping[PlayerSlot, SlotContent], reading: Reading[Any], what: str) -> None:
        changed_keys: set[ItemKey] = set()
        before: dict[ItemKey, int] = {}
        for pslot, new in updates.items():
            old = self._slots.get(pslot)
            if old == new:
                continue
            for k in {x.key for x in (old, new) if x is not None and x.key is not None}:
                if k not in before:
                    before[k] = self.total(k)
                changed_keys.add(k)
        if not changed_keys and not updates:
            return
        for pslot, new in updates.items():
            self._slots[pslot] = new
        if not self.known:
            return  # a partial read cannot establish the inventory
        counts: dict[ItemKey, int] = {}
        snap = self._ledger.snapshot()
        for k in changed_keys:
            if k in self._floating:
                continue
            new_total = self.total(k)
            ledger_total = snap.count(k[0], k[1]) or 0
            if new_total != ledger_total:
                counts[k] = new_total
        if not counts:
            return
        summary = what + ": " + ", ".join(f"{key_label(k)}={n}" for k, n in sorted(counts.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")))
        ev = self._evidence(reading, summary)
        resolves: list[str] = []
        for k, n in counts.items():
            ids = self._match_pending(k, n)
            resolves += ids
            if not ids:
                delta = n - before.get(k, snap.count(k[0], k[1]) or 0)
                if delta:
                    self._changes.append(_Change(stamp=reading.stamp, key=k, delta=delta, evidence=ev))
        self._commit_partial(counts, [ev], reading.stamp, resolves)

    def _commit_partial(self, counts: Mapping[ItemKey, int], evidence: list[Evidence], stamp: Stamp, resolves: Iterable[str]) -> None:
        resolves = list(resolves)
        try:
            self._ledger.commit_partial(counts, evidence, key=self._key, stamp=stamp, resolves=resolves)
        except EvidenceRequired:
            self.stats["evidence_refused"] += 1
            return
        for pid in resolves:
            self._baselines.pop(pid, None)
        self.stats["partial_commits"] += 1
        self.stats["resolved"] += len(resolves)
        detail = ", ".join(f"{key_label(k)}={n}" for k, n in counts.items())
        if resolves:
            detail += f"; resolved {', '.join(resolves)}"
        self._publish(LedgerCommitted(ledger="inventory", detail=f"partial read: {detail}"))

    def _match_pending(self, key: ItemKey, new_total: int) -> list[str]:
        """Longest run of consecutive pending deltas on ``key`` explaining the new total."""
        snap = self._ledger.snapshot()
        pend = [
            p for p in snap.pending
            if p.status is PendingStatus.UNVERIFIED and (p.delta.item, p.delta.variant) == key
        ]
        best: list[str] = []
        for s, first in enumerate(pend):
            base = self._baselines.get(first.pending_id)
            if base is None or base.total is None:
                continue
            acc = base.total
            for e in range(s, len(pend)):
                acc += pend[e].delta.delta
                if acc == new_total and (e - s + 1) > len(best):
                    best = [p.pending_id for p in pend[s : e + 1]]
        return best

    def _partial_from_hud(self, hud: HudState, reading: Reading[HudState]) -> None:
        updates: dict[PlayerSlot, SlotContent] = {}
        if len(hud.hotbar) == 9:
            for i, r in enumerate(hud.hotbar):
                c = slot_content(r, self._cfg.min_slot_confidence)
                if c is not None:
                    updates[HOTBAR_SLOTS[i]] = c
        if hud.offhand is not None:
            c = slot_content(hud.offhand, self._cfg.min_slot_confidence)
            if c is not None:
                updates[OFFHAND_SLOT] = c
        if updates:
            self._apply_slots(updates, reading, "hotbar read")

    def _partial_from_screen(self, st: ScreenState, reading: Reading[ScreenState]) -> None:
        cursor = None if st.cursor is None else slot_content(st.cursor, self._cfg.min_slot_confidence)
        if cursor is None or cursor.key is not None:
            return  # an item is in flight (or the cursor is unread): slot totals are ambiguous
        grid = CRAFT_GRID_SLOTS.get(st.screen)
        if grid is not None:
            for sid in grid:
                r = st.slots.get(sid)
                c = None if r is None else slot_content(r, self._cfg.min_slot_confidence)
                if c is None:
                    return  # an unread grid slot could hold any item: no partial commit at all
                if c.key is not None:
                    # in the grid now, back in some player slot on close: wait for a full read
                    self._floating.add(c.key)
        updates: dict[PlayerSlot, SlotContent] = {}
        for sid, pslot in SCREEN_PLAYER_SLOTS[st.screen].items():
            if pslot.startswith("craft."):
                continue
            r = st.slots.get(sid)
            if r is None:
                continue
            c = slot_content(r, self._cfg.min_slot_confidence)
            if c is not None:
                updates[pslot] = c
        if updates:
            self._apply_slots(updates, reading, f"{st.screen.value} player grid read")

    def _container_contents(self, st: ScreenState, reading: Reading[ScreenState]) -> ContainerContents:
        counts: dict[ItemKey, int] = {}
        complete = True
        for sid in CONTAINER_OWN_SLOTS[st.screen]:
            r = st.slots.get(sid)
            c = None if r is None else slot_content(r, self._cfg.min_slot_confidence)
            if c is None:
                complete = False
                continue
            if c.key is not None:
                counts[c.key] = counts.get(c.key, 0) + c.count
        return ContainerContents(screen=st.screen, counts=counts, stamp=reading.stamp, provenance=reading.provenance, complete=complete)

    # -- death ----------------------------------------------------------------------------------------
    def on_death(self, death_reading: Reading[Any]) -> dict[ItemKey, int] | None:
        """Commit the dropped (empty) inventory. Returns the counts that were dropped, if known."""
        snap = self._ledger.snapshot()
        dropped = snap.counts() if snap.known else None
        ev = Evidence(
            kind=EvidenceKind.READING,
            provenance=death_reading.provenance,
            stamp=death_reading.stamp,
            source=death_reading.source,
            summary="death screen read: the inventory was dropped at the death point",
        )
        try:
            self._ledger.commit_full({}, [ev], key=self._key, stamp=death_reading.stamp)
        except EvidenceRequired:
            self.stats["evidence_refused"] += 1
            self._slots = {}
            return dropped
        self._slots = {s: EMPTY for s in PERSISTENT_SLOTS}
        self._floating = set()
        self._changes.clear()
        self._publish(LedgerCommitted(ledger="inventory", detail="death: inventory dropped (committed empty)"))
        return dropped


# -- armour worn (the ``worldmodel.armor_worn`` extra) ----------------------------------------------------------

ARMOR_WORN_EXTRA = "worldmodel.armor_worn"
"""Extras key consumed by the gates (``rsg.gates.signals.ArmorWorn``: ``items``, ``complete``)."""

ARMOR_MENU_SLOTS: tuple[int, ...] = (5, 6, 7, 8)
"""Inventory-screen menu slots of the head, chest, legs and feet armour."""


@dataclass
class _ArmorRead:
    items: tuple[ItemId, ...]
    complete: bool
    reading: Reading[Any]
    hud_armor: int | None


class ArmorTracker:
    """Armour slots as read on the inventory screen.

    While the screen is open the read is published with the screen reading's provenance
    (PIXEL_GUI). A complete read is then kept and published as a LEDGER value once the
    screen closes, for as long as the HUD armour points stay what they were around the
    read: equipping, removing or breaking a piece changes them, and the kept value is
    dropped (unknown) on any change, on death, or when no HUD armour baseline was seen
    within ``armor_baseline_max_ticks`` of the read.
    """

    def __init__(self, config: WorldModelConfig) -> None:
        self._cfg = config
        self._live: _ArmorRead | None = None
        self._kept: _ArmorRead | None = None
        self.stats: dict[str, int] = {"armor_reads": 0, "armor_invalidated": 0}

    def observe(self, screen: Reading[ScreenState] | None, hud: Reading[HudState] | None) -> None:
        """Apply this tick's FRESH screen / HUD readings (None when not fresh)."""
        self._live = None
        hud_armor = hud.value.armor if hud is not None and hud.known else None
        if screen is not None and screen.known and screen.value.screen is ScreenType.INVENTORY:
            st: ScreenState = screen.value
            items: list[ItemId] = []
            complete = True
            for sid in ARMOR_MENU_SLOTS:
                r = st.slots.get(sid)
                c = None if r is None else slot_content(r, self._cfg.min_slot_confidence)
                if c is None:
                    complete = False
                    continue
                if c.key is not None:
                    items.append(c.key[0])
            self._live = _ArmorRead(tuple(items), complete, screen, hud_armor)
            if complete:
                self._kept = self._live
                self.stats["armor_reads"] += 1
            return
        kept = self._kept
        if kept is None or hud_armor is None or hud is None:
            return
        if kept.hud_armor is None:
            if age_ticks(hud.stamp, kept.reading.stamp) <= self._cfg.armor_baseline_max_ticks:
                kept.hud_armor = hud_armor
            else:
                self._kept = None
                self.stats["armor_invalidated"] += 1
        elif hud_armor != kept.hud_armor:
            self._kept = None  # a piece was equipped, removed or broke since the read
            self.stats["armor_invalidated"] += 1

    def forget(self) -> None:
        """Death: the armour was dropped with the inventory."""
        self._live = None
        self._kept = None

    def extra(self) -> Reading[Any] | None:
        """The ``worldmodel.armor_worn`` reading for this tick, or None when unknown."""
        if self._live is not None:
            r = self._live.reading
            return Reading(
                value={"items": self._live.items, "complete": self._live.complete},
                status=ReadingStatus.OK if r.status is ReadingStatus.OK else ReadingStatus.LOW_CONFIDENCE,
                confidence=r.confidence, provenance=r.provenance, stamp=r.stamp, source="worldmodel.armor_worn<-" + r.source,
            )
        k = self._kept
        if k is not None and k.hud_armor is not None:
            return Reading(
                value={"items": k.items, "complete": True},
                status=ReadingStatus.OK, confidence=k.reading.confidence, provenance=Provenance.LEDGER, stamp=k.reading.stamp,
                source="worldmodel.armor_worn.ledger",
                detail=f"armour slots as last read on the inventory screen; HUD armour {k.hud_armor} unchanged since",
            )
        return None
