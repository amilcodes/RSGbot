"""The compact state digest for the strategist (STATE_DIGEST section) and the arbiter.

Properties
    * Stable key order: the top level is exactly :data:`DIGEST_KEYS`, nested dicts are
      built in a fixed order, lists are sorted deterministically. The same view always
      renders to the same JSON (prefix caching, logging diffs).
    * Unknown stays explicit: unknown values are ``None`` with a status, never 0 / empty.
    * No game text: chat, death messages, boss-bar names and screen titles are left out
      (game text is data and is quoted only by the context assembler), so the digest is
      safe to place outside a quoted data block.
    * Compact: floats rounded, ``minecraft:`` prefixes dropped, bounded list lengths.
"""

import json
from typing import Any, Iterable

from rsg.core.errors import ContractViolation
from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus, PendingStatus
from rsg.core.observation import Detection, HazardObservation, Reading, ReadingStatus
from rsg.core.units import Dimension, Vec3, yaw_to
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import READING_FIELDS, WorldView

from .config import WorldModelConfig
from .inventory import key_label

DIGEST_KEYS: tuple[str, ...] = (
    "seq",
    "phase",
    "stage_epoch",
    "igt",
    "position",
    "dimension",
    "facing",
    "vitals",
    "inventory",
    "milestones",
    "threats",
    "hazards",
    "coords",
    "death",
    "screen",
    "bossbar",
    "channels",
)
"""Top-level digest keys, in order. Changing this order is a contract change."""

POSITION_UNCERTAINTY_EXTRA = "worldmodel.position_uncertainty"
VERTICAL_UNCERTAINTY_EXTRA = "worldmodel.vertical_uncertainty"
DEATH_POINT_EXTRA = "worldmodel.death_point"
PHASE_CLOCK_EXTRA = "worldmodel.phase_clock"

_DIM_SHORT = {Dimension.OVERWORLD: "overworld", Dimension.NETHER: "nether", Dimension.END: "end"}
_ATTR_SKIP = frozenset({"retired_reason", "message_key", "source", "contents_match", "anchor_fix_tick"})


def _r(v: float | None, nd: int = 1) -> float | None:
    return None if v is None else round(float(v), nd)


def _vec(p: Vec3) -> list[float | None]:
    return [_r(p.x), _r(p.y), _r(p.z)]


def _status(r: Reading[Any]) -> str:
    return r.status.value


def _short(item: str) -> str:
    return item.split(":", 1)[1] if item.startswith("minecraft:") else item


def _compact_attr(v: Any) -> tuple[bool, Any]:
    if v is None or isinstance(v, (bool, int, str)):
        return True, v
    if isinstance(v, float):
        return True, round(v, 2)
    if isinstance(v, dict) and len(v) <= 16 and all(isinstance(x, (int, float, str, bool)) or x is None for x in v.values()):
        return True, {str(k): (round(x, 2) if isinstance(x, float) else x) for k, x in sorted(v.items(), key=lambda kv: str(kv[0]))}
    if isinstance(v, (list, tuple)) and len(v) <= 8 and all(isinstance(x, (int, float, str, bool)) or x is None for x in v):
        return True, [round(x, 2) if isinstance(x, float) else x for x in v]
    return False, None


def _attrs(e: CoordEntry) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in sorted(e.attrs):
        if k in _ATTR_SKIP:
            continue
        ok, v = _compact_attr(e.attrs[k])
        if ok:
            out[k] = v
    return out


def _position(view: WorldView) -> dict[str, Any]:
    r = view.position
    p = r.value_or_none()
    unc = view.extras.get(POSITION_UNCERTAINTY_EXTRA)
    vunc = view.extras.get(VERTICAL_UNCERTAINTY_EXTRA)
    return {
        "status": _status(r),
        "xyz": None if p is None else _vec(p),
        "confidence": _r(r.confidence, 2),
        "provenance": r.provenance.value,
        "uncertainty_blocks": None if unc is None or not unc.known else _r(unc.value, 1),
        "vertical_uncertainty_blocks": None if vunc is None or not vunc.known else _r(vunc.value, 1),
    }


def _dimension(view: WorldView) -> dict[str, Any]:
    d = view.dimension.value_or_none()
    return {"value": None if d is None else _DIM_SHORT.get(d, d.value), "status": _status(view.dimension), "confidence": _r(view.dimension.confidence, 2)}


def _facing(view: WorldView) -> dict[str, Any]:
    f = view.facing.value_or_none()
    return {
        "yaw": None if f is None else _r(f.yaw),
        "pitch": None if f is None else _r(f.pitch),
        "cardinal": None if f is None else f.cardinal().value,
        "status": _status(view.facing),
    }


def _vitals(view: WorldView) -> dict[str, Any]:
    h = view.hud.value_or_none()
    effects = None
    if h is not None and h.effects is not None:
        effects = sorted(
            [{"effect": _short(e.effect), "remaining_s": _r(e.remaining_s, 0), "amplifier": e.amplifier} for e in h.effects],
            key=lambda d: str(d["effect"]),
        )
    return {
        "status": _status(view.hud),
        "health": None if h is None else h.health,
        "absorption": None if h is None else h.absorption,
        "hunger": None if h is None else h.hunger,
        "air": None if h is None else h.air,
        "armor": None if h is None else h.armor,
        "on_fire": None if h is None else h.on_fire,
        "in_lava": None if h is None else h.in_lava_overlay,
        "underwater": None if h is None else h.underwater,
        "effects": effects,
    }


def _inventory(view: WorldView) -> dict[str, Any]:
    inv = view.inventory
    items: dict[str, int] | None = None
    if inv.known:
        counts = inv.counts()
        items = {key_label(k): counts[k] for k in sorted(counts, key=lambda k: (k[0], k[1] or ""))}
    pending = sorted(
        (
            {"item": key_label((p.delta.item, p.delta.variant)), "delta": p.delta.delta, "reason": p.delta.reason, "by": p.proposer}
            for p in inv.pending
            if p.status is PendingStatus.UNVERIFIED
        ),
        key=lambda d: (str(d["item"]), int(d["delta"]), str(d["reason"]), str(d["by"])),
    )
    return {
        "known": inv.known,
        "items": items,
        "pending": pending,
        "last_full_read_tick": None if inv.last_full_verify is None else inv.last_full_verify.tick,
    }


def _is_threat(d: Detection, prefixes: Iterable[str]) -> bool:
    return any(d.cls.startswith(p) for p in prefixes)


def _threats(view: WorldView, cfg: WorldModelConfig) -> list[dict[str, Any]] | None:
    dets = view.detections.value_or_none()
    if dets is None:
        return None
    ts = [d for d in dets if _is_threat(d, cfg.threat_classes)]
    ts.sort(key=lambda d: (d.distance_est is None, d.distance_est if d.distance_est is not None else 0.0, d.cls, d.track_id or -1))
    return [
        {
            "cls": d.cls.replace("entity.minecraft.", ""),
            "distance": _r(d.distance_est),
            "yaw_offset": _r(d.yaw_offset_deg),
            "world_yaw": _r(d.world_yaw),
            "track": d.track_id,
            "tags": sorted(d.tags),
            "confidence": _r(d.confidence, 2),
        }
        for d in ts[: cfg.digest_max_threats]
    ]


def _hazards(view: WorldView, cfg: WorldModelConfig) -> list[dict[str, Any]] | None:
    hz = view.hazards.value_or_none()
    if hz is None:
        return None
    items: list[HazardObservation] = sorted(
        hz, key=lambda h: (h.distance_est is None, h.distance_est if h.distance_est is not None else 0.0, h.kind.value)
    )
    return [
        {"kind": h.kind.value, "distance": _r(h.distance_est), "yaw_offset": _r(h.yaw_offset_deg), "depth": _r(h.depth_blocks), "confidence": _r(h.confidence, 2)}
        for h in items[: cfg.digest_max_threats]
    ]


def _coords(view: WorldView, cfg: WorldModelConfig) -> dict[str, list[dict[str, Any]]]:
    here = view.position.value_or_none()
    dim_now = view.dimension.value_or_none()
    out: dict[str, list[dict[str, Any]]] = {}
    for kind in CoordKind:
        es = [e for e in view.coords.entries if e.kind is kind and e.status is EntryStatus.ACCEPTED]
        if not es:
            continue
        es.sort(key=lambda e: (-e.stamp.wall, e.entry_id))
        rows = []
        for e in es[: cfg.digest_max_entries_per_kind]:
            same = here is not None and dim_now is e.dimension
            dist = _r(e.pos.horizontal_distance(here)) if same and here is not None else None
            bearing = None
            if same and here is not None and (e.pos.x != here.x or e.pos.z != here.z):
                bearing = _r(yaw_to(here, e.pos))
            rows.append(
                {
                    "id": e.entry_id,
                    "dim": _DIM_SHORT.get(e.dimension, e.dimension.value),
                    "xyz": _vec(e.pos),
                    "distance": dist,
                    "yaw_to": bearing,
                    "confidence": _r(e.confidence, 2),
                    "attrs": _attrs(e),
                }
            )
        out[kind.value] = rows
    return out


def _death(view: WorldView) -> dict[str, Any]:
    d = view.death.value_or_none()
    dp = view.extras.get(DEATH_POINT_EXTRA)
    last = dp.value if dp is not None and dp.known else None
    return {
        "dead": None if d is None else d.dead,
        "cause": None if d is None or d.cause is None else d.cause.value,
        "last_death_point": last,
    }


def _minutes(ticks: float) -> float:
    return round(ticks / (TICKS_PER_SECOND * 60.0), 2)


def _milestones(view: WorldView) -> dict[str, Any]:
    """The milestone clock: what was reached when (IGT), and how long the current phase has run."""
    now = view.clock.igt_ticks
    reached = [
        {
            "id": r.milestone_id,
            "phase": r.phase,
            "tick": r.reached_at.tick,
            "igt_min": None if r.reached_at.tick is None else _minutes(r.reached_at.tick),
        }
        for r in view.milestones.records
    ]
    last_tick = next((r.reached_at.tick for r in reversed(view.milestones.records) if r.reached_at.tick is not None), None)
    pc = view.extras.get(PHASE_CLOCK_EXTRA)
    started = pc.value.get("started_tick") if pc is not None and pc.known and isinstance(pc.value, dict) else None
    return {
        "reached": reached,
        "count": len(reached),
        "since_last_min": None if last_tick is None else _minutes(max(0, now - last_tick)),
        "phase_started_tick": started,
        "phase_elapsed_min": None if started is None else _minutes(max(0, now - started)),
    }


def _channels(view: WorldView) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {"stale": [], "low_confidence": [], "unknown": [], "unavailable": []}
    for name in READING_FIELDS:
        st = getattr(view, name).status
        if st is ReadingStatus.STALE:
            buckets["stale"].append(name)
        elif st is ReadingStatus.LOW_CONFIDENCE:
            buckets["low_confidence"].append(name)
        elif st is ReadingStatus.UNKNOWN:
            buckets["unknown"].append(name)
        elif st is ReadingStatus.UNAVAILABLE:
            buckets["unavailable"].append(name)
    return buckets


def build_digest(view: WorldView, config: WorldModelConfig | None = None) -> dict[str, Any]:
    """Compact, deterministic state digest of ``view`` with keys :data:`DIGEST_KEYS`."""
    cfg = config or WorldModelConfig()
    ck = view.clock
    scr = view.screen.value_or_none()
    bb = view.bossbar.value_or_none()
    d: dict[str, Any] = {
        "seq": view.seq,
        "phase": view.phase,
        "stage_epoch": view.stage_epoch,
        "igt": {
            "minutes": _minutes(ck.igt_ticks),
            "exact": ck.igt_exact,
            "paused": ck.paused,
            "day_time_ticks": ck.day_time_ticks,
        },
        "position": _position(view),
        "dimension": _dimension(view),
        "facing": _facing(view),
        "vitals": _vitals(view),
        "inventory": _inventory(view),
        "milestones": _milestones(view),
        "threats": _threats(view, cfg),
        "hazards": _hazards(view, cfg),
        "coords": _coords(view, cfg),
        "death": _death(view),
        "screen": None if scr is None else scr.screen.value,
        "bossbar": None if bb is None else {"fraction": _r(bb.fraction, 3)},
        "channels": _channels(view),
    }
    if tuple(d) != DIGEST_KEYS:
        raise ContractViolation("digest keys drifted from DIGEST_KEYS")
    return d


def digest_json(digest: dict[str, Any]) -> str:
    """Canonical compact JSON rendering (key order preserved, no whitespace)."""
    return json.dumps(digest, separators=(",", ":"), ensure_ascii=False)
