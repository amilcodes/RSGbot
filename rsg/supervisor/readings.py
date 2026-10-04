"""Small, fail-closed readers over a WorldView shared by predicates, invariants and milestone checks.

Evidence levels follow the gates (rsg.gates.policy): *danger* (any value-carrying reading)
proves a hazard is present; *confident* (OK, at or above the risk policy's confidence
floor, not ASSUMED) is needed to conclude a positive condition from a reading. Ledger
reads are verified by construction (the WorldModel commits only on accepted evidence).
Unknown is ``None`` everywhere, never 0, False or an empty inventory.
"""

from typing import Any, Iterable

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.items import IRREPLACEABLE_ITEMS, ItemId
from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus, InventoryItem
from rsg.core.observation import Reading
from rsg.core.provenance import DERIVED_PROVENANCES
from rsg.core.units import Dimension, Vec3
from rsg.core.worldview import WorldView
from rsg.gates.policy import confident_value, danger_value
from rsg.gates.signals import coerce_payload

from .signals import BANK_KINDS_ATTR_CONTENTS, parse_contents

__all__ = [
    "BUCKET_ITEMS",
    "IRON_ITEMS",
    "accepted",
    "bed_spawn",
    "chest_contents",
    "count_of",
    "count_matching",
    "dimension_of",
    "entry_destroyed",
    "entry_evidence",
    "extra_payload",
    "held_items",
    "inventory_evidence",
    "irreplaceables_in",
    "latest",
    "nearest_to",
    "position_of",
    "position_reading",
    "reading_evidence",
]

BUCKET_ITEMS: tuple[ItemId, ...] = ("minecraft:bucket", "minecraft:water_bucket", "minecraft:lava_bucket")
IRON_ITEMS: tuple[ItemId, ...] = (
    "minecraft:iron_ingot",
    "minecraft:iron_ore",
    "minecraft:iron_nugget",
    "minecraft:iron_pickaxe",
    "minecraft:iron_axe",
    "minecraft:shield",
    "minecraft:flint_and_steel",
    *BUCKET_ITEMS,
)
"""Items that show an iron source was found ("iron in hand", ow.iron_deadline)."""


# --- inventory -------------------------------------------------------------------------------------------------


def count_of(view: WorldView, item: ItemId, variant: str | None = None) -> int | None:
    """Verified count of one item (``None`` when the inventory is not established)."""
    return view.inventory.count(item, variant)


def count_matching(view: WorldView, items: Iterable[ItemId] = (), *, suffix: str | None = None, any_variant: bool = True) -> int | None:
    """Sum of verified counts of the listed items (any variant) and/or items ending in ``suffix``."""
    inv = view.inventory
    if not inv.known:
        return None
    wanted = set(items)
    n = 0
    for it in inv.items:
        if it.item in wanted or (suffix is not None and it.item.endswith(suffix)):
            if any_variant or it.variant is None:
                n += it.count
    return n


def held_items(view: WorldView, pred: Any) -> list[InventoryItem]:
    """Inventory entries for which ``pred(item_id, variant)`` holds (empty when unknown)."""
    inv = view.inventory
    if not inv.known:
        return []
    return [it for it in inv.items if pred(it.item, it.variant)]


def inventory_evidence(items: Iterable[InventoryItem], summary: str) -> list[Evidence]:
    """Evidence for a milestone from committed inventory entries (their commit provenance and stamp)."""
    out: list[Evidence] = []
    for it in items:
        out.append(
            Evidence(
                kind=EvidenceKind.INVENTORY_READ,
                provenance=it.provenance,
                stamp=it.verified_at,
                source="supervisor.inventory",
                summary=f"{summary}: {it.count}x {it.item}{'[' + it.variant + ']' if it.variant else ''}",
            )
        )
    return out


def irreplaceables_in(counts: dict[tuple[ItemId, str | None], int]) -> dict[tuple[ItemId, str | None], int]:
    return {k: n for k, n in counts.items() if k in IRREPLACEABLE_ITEMS and n > 0}


# --- readings --------------------------------------------------------------------------------------------------


def reading_evidence(reading: Reading[Any], kind: EvidenceKind, summary: str) -> Evidence:
    return Evidence(kind=kind, provenance=reading.provenance, stamp=reading.stamp, source=reading.source, summary=summary)


def dimension_of(view: WorldView, floor: float) -> Dimension | None:
    """Confident dimension: the fused reading, or the F3 readout's dimension line."""
    d = confident_value(view.dimension, floor)
    if d is not None:
        return d
    f3 = confident_value(view.f3, floor)
    return None if f3 is None else f3.dimension


def position_of(view: WorldView, floor: float) -> Vec3 | None:
    p = confident_value(view.position, floor)
    if p is not None:
        return p
    f3 = confident_value(view.f3, floor)
    return None if f3 is None else f3.xyz


def position_reading(view: WorldView, floor: float, *, evidence_only: bool = False) -> tuple[Vec3, Reading[Any]] | None:
    """A confident position together with the reading that produced it.

    With ``evidence_only=True`` only readings whose provenance can be evidence qualify (a
    dead-reckoned or calculated fused position is skipped in favour of the F3 readout), so
    a milestone built on the result cites the reading that actually measured the position.
    """
    cands: list[tuple[Vec3 | None, Reading[Any]]] = []
    p = confident_value(view.position, floor)
    cands.append((p, view.position))
    f3 = confident_value(view.f3, floor)
    cands.append((None if f3 is None else f3.xyz, view.f3))
    for pos, r in cands:
        if pos is None:
            continue
        if evidence_only and r.provenance in DERIVED_PROVENANCES:
            continue
        return pos, r
    return None


def extra_payload(view: WorldView, key: str, model: Any, *, floor: float | None = None) -> Any | None:
    """An extras payload at danger level (``floor=None``) or confident level, coerced to ``model``."""
    r = view.extra(key)
    if r is None:
        return None
    raw = danger_value(r) if floor is None else confident_value(r, floor)
    return coerce_payload(raw, model)


# --- coordinate book -------------------------------------------------------------------------------------------


def accepted(view: WorldView, kind: CoordKind, dimension: Dimension | None = None) -> list[CoordEntry]:
    return view.coords.query(kind, dimension)


def latest(entries: Iterable[CoordEntry]) -> CoordEntry | None:
    es = list(entries)
    return max(es, key=lambda e: (e.stamp.tick if e.stamp.tick is not None else -1, e.stamp.wall)) if es else None


def nearest_to(entries: Iterable[CoordEntry], pos: Vec3) -> CoordEntry | None:
    es = list(entries)
    return min(es, key=lambda e: e.pos.distance(pos)) if es else None


def entry_destroyed(e: CoordEntry) -> bool:
    if e.attrs.get("destroyed") is True or e.attrs.get("intact") is False:
        return True
    reason = e.attrs.get("retired_reason")
    return e.status is EntryStatus.RETIRED and isinstance(reason, str) and "destroy" in reason.lower()


def bed_spawn(view: WorldView) -> CoordEntry | None:
    """The active, message-confirmed respawn point (latest), or ``None``."""
    beds = [
        e
        for e in view.coords.query(CoordKind.BED_SPAWN)
        if e.attrs.get("confirmed_by_message") is True and e.attrs.get("active", True) is not False
    ]
    return latest(beds)


def entry_evidence(e: CoordEntry, summary: str) -> Evidence:
    kind = EvidenceKind.CHAT_MESSAGE if e.kind is CoordKind.BED_SPAWN else EvidenceKind.READING
    return Evidence(kind=kind, provenance=e.provenance, stamp=e.stamp, source=f"coords.{e.entry_id}", summary=summary)


def chest_contents(e: CoordEntry) -> dict[tuple[ItemId, str | None], int] | None:
    return parse_contents(e.attrs.get(BANK_KINDS_ATTR_CONTENTS))

