"""Test helpers: stand-ins for the WorldModel's coordinate-book records (offline tests only).

A scenario world built before the body started (a death in the Nether, a destroyed bank
chest) cannot have produced the WorldModel's records. These helpers write them with the
WorldModel's own attrs so the survival skills read the same shapes they read at run time:

* :func:`record_death_point` (``cause``, ``items_lost``, ``items_dropped`` labels,
  ``despawn_ticks_remaining`` / ``despawn_deadline_tick``, ``recoverable``),
* :func:`record_bed_spawn` (``confirmed_by_message``),
* :func:`record_portal_pair` (OW_PORTAL / NETHER_PORTAL with ``linked_entry_id``),
* :func:`record_chest` (BANK_CHEST / SPARE_KIT_CHEST with ``contents`` labels).

They need the ledger writer's key, which only a test harness holds. Nothing here imports a
body; nothing here is used at run time.
"""

from __future__ import annotations

from typing import Any, Mapping

from rsg.core.ledger import CoordinateBook, CoordKind
from rsg.core.observation import DeathCause
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3

from .items import ItemKey, labels


def _vec(p: tuple[float, float, float] | Vec3) -> Vec3:
    return p if isinstance(p, Vec3) else Vec3(float(p[0]), float(p[1]), float(p[2]))


def record_death_point(
    coords: CoordinateBook,
    key: object,
    dimension: Dimension,
    pos: tuple[float, float, float] | Vec3,
    *,
    cause: DeathCause,
    dropped: Mapping[ItemKey, int],
    remaining_ticks: int | None,
    now_tick: int,
    provenance: Provenance = Provenance.SIM,
) -> str:
    lost = cause.items_lost
    attrs: dict[str, Any] = {
        "cause": cause.value,
        "cause_inferred": False,
        "death_tick": now_tick,
        "items_lost": lost,
        "items_dropped": labels(dropped),
        "items_dropped_known": True,
        "recoverable": (not lost) and (remaining_ticks is None or remaining_ticks > 0),
        "possibly_despawned": False,
        "despawned": False,
        "recovered": False,
        "despawn_ticks_remaining": None if lost else remaining_ticks,
        "despawn_deadline_tick": None if lost or remaining_ticks is None else now_tick + remaining_ticks,
        "position_basis": "last_fix",
    }
    return coords.add(CoordKind.DEATH_POINT, dimension, _vec(pos), key=key, confidence=0.95, provenance=provenance, stamp=Stamp(tick=now_tick, wall=now_tick / 20.0), attrs=attrs)


def record_bed_spawn(coords: CoordinateBook, key: object, pos: tuple[float, float, float] | Vec3, *, now_tick: int, provenance: Provenance = Provenance.SIM) -> str:
    attrs = {"confirmed_by_message": True, "confirmed_tick": now_tick, "message_key": "block.minecraft.set_spawn", "position_basis": "targeted_block"}
    return coords.add(CoordKind.BED_SPAWN, Dimension.OVERWORLD, _vec(pos), key=key, confidence=0.95, provenance=provenance, stamp=Stamp(tick=now_tick, wall=now_tick / 20.0), attrs=attrs)


def record_portal_pair(coords: CoordinateBook, key: object, ow: tuple[float, float, float] | Vec3, nether: tuple[float, float, float] | Vec3, *, now_tick: int, provenance: Provenance = Provenance.SIM) -> tuple[str, str]:
    st = Stamp(tick=now_tick, wall=now_tick / 20.0)
    a = coords.add(CoordKind.OW_PORTAL, Dimension.OVERWORLD, _vec(ow), key=key, confidence=0.95, provenance=provenance, stamp=st, attrs={"uses": 1})
    b = coords.add(CoordKind.NETHER_PORTAL, Dimension.NETHER, _vec(nether), key=key, confidence=0.95, provenance=provenance, stamp=st, attrs={"uses": 1, "linked_entry_id": a})
    coords.update_attrs(a, {"linked_entry_id": b}, key=key)
    return a, b


def record_chest(
    coords: CoordinateBook,
    key: object,
    kind: CoordKind,
    dimension: Dimension,
    pos: tuple[float, float, float] | Vec3,
    *,
    contents: Mapping[ItemKey, int],
    now_tick: int,
    provenance: Provenance = Provenance.SIM,
    **attrs: Any,
) -> str:
    return coords.add(kind, dimension, _vec(pos), key=key, confidence=0.95, provenance=provenance, stamp=Stamp(tick=now_tick, wall=now_tick / 20.0), attrs={"contents": labels(contents), **attrs})
