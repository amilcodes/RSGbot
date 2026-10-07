"""Pure death-recovery planning: what died where, and can the corpse run beat the despawn clock.

Dropped items despawn after ``items.despawn_ticks_loaded`` ticks of *loaded* time; Nether
time is frozen while the player is in the Overworld (``nether.frozen_while_player_in_overworld``).
The world model keeps the pessimistic loaded-time integral per death point and publishes
``despawn_ticks_remaining`` (and ``despawn_deadline_tick``) on the DEATH_POINT entry and in
the ``worldmodel.death_point`` extra. The corpse run is feasible when

    clock_ticks(travel legs that run the clock) + pickup_ticks + margin_ticks <= remaining

where the margin is the risk policy's ``corpse_run_margin_s``. Lava and void deaths are
unrecoverable (``DeathCause.items_lost``): no corpse run, restock from the spare kit. An End
death is answered by ``endgame.respawn_and_reenter``. Unknown inputs fail closed: no
despawn figure means no corpse run.

Stale figures: without the live extra, the entry's ``despawn_ticks_remaining`` is only as
fresh as its last attr write, so the remaining time is taken from ``despawn_deadline_tick``
(written together with it: the latest safe arrival) minus the current tick, else from the
remaining figure minus the ticks since the entry's stamp (:meth:`DeathPoint.remaining_at`).

Cause: the death screen, then the recorded cause, then a lava hazard at the death point.
Lava subtitles alone are not evidence (the Nether is full of lava sounds, and a burning
mob is not lava): they count only together with a lava hazard near the death point, and the
caller passes only those heard on the death screen. An UNKNOWN cause gets a corpse run (the
motor's lava margins still apply).
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus
from rsg.core.observation import DeathCause, DeathInfo, HazardKind, HazardObservation, Subtitle
from rsg.core.provenance import Provenance
from rsg.core.units import Dimension, Vec3, seconds_to_ticks
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView

from .items import ItemKey, from_labels

DEATH_POINT_EXTRA = "worldmodel.death_point"
LAVA_SUBTITLE_KEYS: frozenset[str] = frozenset({"subtitles.block.lava.pop", "subtitles.block.lava.ambient"})
"""Lava sounds (``entity.generic.burn`` is any burning entity: fire, not lava)."""


class DeathPoint(BaseModel):
    """The latest recorded death (from the DEATH_POINT entry, refreshed by the world model's extra)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    entry_id: str | None
    dimension: Dimension
    pos: Vec3
    cause: DeathCause = DeathCause.UNKNOWN
    cause_inferred: bool = False
    items_lost: bool | None = None
    recoverable: bool | str | None = None
    despawned: bool = False
    recovered: bool = False
    despawn_ticks_remaining: int | None = None
    despawn_deadline_tick: int | None = None
    clock_running: bool | None = None
    items_dropped: dict[str, int] = Field(default_factory=dict)
    position_uncertainty: float | None = None
    tick: int | None = None
    stamp_tick: int | None = None
    """IGT tick of the entry's stamp (the death record), the age basis of a stale remaining figure."""
    provenance: Provenance = Provenance.DEAD_RECKONED

    @property
    def expected(self) -> dict[ItemKey, int]:
        return from_labels(self.items_dropped)

    def remaining_at(self, now_tick: int) -> int | None:
        """Pessimistic loaded ticks left at ``now_tick`` from the recorded figures (no live extra).

        ``despawn_deadline_tick`` minus now when known (it was written together with the
        remaining figure); else the remaining figure minus the ticks since the entry's stamp;
        else None (fail closed)."""
        if self.despawn_deadline_tick is not None:
            return self.despawn_deadline_tick - now_tick
        if self.despawn_ticks_remaining is not None and self.stamp_tick is not None:
            return self.despawn_ticks_remaining - max(0, now_tick - self.stamp_tick)
        return None

    @classmethod
    def from_entry(cls, e: CoordEntry, extra: dict[str, Any] | None = None) -> "DeathPoint":
        a = dict(e.attrs)
        if extra is not None and extra.get("entry_id") in (None, e.entry_id):
            for k in ("recoverable", "despawned", "recovered", "despawn_ticks_remaining", "despawn_deadline_tick", "clock_running", "items_lost"):
                if k in extra:
                    a[k] = extra[k]
        try:
            cause = DeathCause(str(a.get("cause", "unknown")))
        except ValueError:
            cause = DeathCause.UNKNOWN
        dropped = a.get("items_dropped")
        return cls(
            entry_id=e.entry_id,
            dimension=e.dimension,
            pos=e.pos,
            cause=cause,
            cause_inferred=a.get("cause_inferred") is True,
            items_lost=a.get("items_lost") if isinstance(a.get("items_lost"), bool) else None,
            recoverable=a.get("recoverable") if isinstance(a.get("recoverable"), (bool, str)) else None,
            despawned=a.get("despawned") is True,
            recovered=a.get("recovered") is True,
            despawn_ticks_remaining=_int_or_none(a.get("despawn_ticks_remaining")),
            despawn_deadline_tick=_int_or_none(a.get("despawn_deadline_tick")),
            clock_running=a.get("clock_running") if isinstance(a.get("clock_running"), bool) else None,
            items_dropped={str(k): int(v) for k, v in (dropped or {}).items() if isinstance(v, int)} if isinstance(dropped, dict) else {},
            position_uncertainty=_float_or_none(a.get("position_uncertainty_blocks")),
            tick=_int_or_none(a.get("death_tick")) if a.get("death_tick") is not None else e.stamp.tick,
            stamp_tick=e.stamp.tick,
            provenance=e.provenance,
        )

    @classmethod
    def from_view(cls, view: WorldView) -> "DeathPoint | None":
        """The latest accepted, not-retired death point (None when the run has none)."""
        entries = [e for e in view.coords.query(CoordKind.DEATH_POINT) if e.status is EntryStatus.ACCEPTED]
        if not entries:
            return None
        e = max(entries, key=lambda x: (x.stamp.tick if x.stamp.tick is not None else -1, x.stamp.wall))
        r = view.extra(DEATH_POINT_EXTRA)
        extra = r.value_or_none() if r is not None else None
        return cls.from_entry(e, extra if isinstance(extra, dict) else None)


def _int_or_none(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _float_or_none(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def classify_cause(
    recorded: DeathCause | None,
    info: DeathInfo | None = None,
    *,
    subtitles: Iterable[Subtitle] = (),
    hazards: Iterable[HazardObservation] = (),
    death_pos: Vec3 | None = None,
    lava_radius: float = 1.5,
    subtitle_lava_radius: float = 4.0,
) -> tuple[DeathCause, str]:
    """(cause, basis): the death screen first, then the recorded cause, then lava evidence.

    Lava evidence: a lava hazard observed within ``lava_radius`` of the death point; or a lava
    sound (``subtitles``: pass only those heard on the death screen) together with a lava
    hazard within ``subtitle_lava_radius`` of it. Subtitles alone never classify (ambient lava
    is everywhere in the Nether). Anything else stays UNKNOWN: the corpse run is attempted.
    """
    if info is not None and info.cause is not None and info.cause is not DeathCause.UNKNOWN:
        return info.cause, "death_screen"
    if recorded is not None and recorded is not DeathCause.UNKNOWN:
        return recorded, "death_point"
    if death_pos is None:
        return DeathCause.UNKNOWN, "unknown"
    lava = [h.position.distance(death_pos) for h in hazards if h.kind is HazardKind.LAVA and h.position is not None]
    if any(d <= lava_radius for d in lava):
        return DeathCause.LAVA, "hazards"
    if any(s.matches_key(k) for s in subtitles for k in LAVA_SUBTITLE_KEYS) and any(d <= subtitle_lava_radius for d in lava):
        return DeathCause.LAVA, "hazards+subtitles"
    return DeathCause.UNKNOWN, "unknown"


class TravelLeg(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    kind: Literal["walk", "portal"]
    dimension: Dimension
    start: Vec3 | None
    end: Vec3
    blocks: float = Field(ge=0.0)
    ticks: int = Field(ge=0)
    runs_clock: bool


class CorpseRunPlan(BaseModel):
    """The legs of a corpse run and its slack against the pessimistic despawn clock."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    feasible: bool
    reason: str  # registered reason code when infeasible, "core.ok" otherwise
    detail: str = ""
    legs: tuple[TravelLeg, ...] = ()
    remaining_ticks: int | None = None
    margin_ticks: int = 0
    pickup_ticks: int = 0
    travel_ticks: int | None = None
    clock_ticks: int | None = None

    @property
    def slack_ticks(self) -> int | None:
        if self.remaining_ticks is None or self.clock_ticks is None:
            return None
        return self.remaining_ticks - self.clock_ticks - self.margin_ticks


def walk_ticks(a: Vec3, b: Vec3, *, speed_bps: float, detour: float) -> tuple[float, int]:
    """(path blocks, ticks) for a walk from ``a`` to ``b`` with a detour factor."""
    d = a.horizontal_distance(b) * detour + abs(a.y - b.y)
    return d, int(math.ceil(d / max(speed_bps, 1e-6) * TICKS_PER_SECOND))


def plan_corpse_run(
    death: DeathPoint,
    here: Vec3,
    here_dim: Dimension,
    *,
    ow_portal: Vec3 | None,
    nether_portal: Vec3 | None,
    speed_bps: float,
    detour: float,
    margin_s: float,
    pickup_ticks: int,
    portal_ticks: int,
    nether_frozen: bool,
    remaining_ticks: int | None = None,
    now_tick: int | None = None,
) -> CorpseRunPlan:
    """Legs and feasibility of the corpse run from ``here`` (see the module docstring).

    ``remaining_ticks``: the live figure (the world model's extra, aged to now). Without it,
    ``now_tick`` ages the recorded figures (:meth:`DeathPoint.remaining_at`); without both, the
    recorded remaining figure is used as it is (pure planning only)."""
    margin = seconds_to_ticks(margin_s)
    if death.recovered:
        return CorpseRunPlan(feasible=False, reason="survival.not_needed", detail="the world model reports the items recovered", margin_ticks=margin)
    if death.dimension is Dimension.END:
        return CorpseRunPlan(feasible=False, reason="survival.end_death", detail="End deaths re-enter through the stronghold portal", margin_ticks=margin)
    if death.cause.items_lost or death.items_lost is True:
        return CorpseRunPlan(feasible=False, reason="survival.death_unrecoverable", detail=f"{death.cause.value}: the items are destroyed", margin_ticks=margin)
    if death.despawned or death.recoverable is False:
        return CorpseRunPlan(feasible=False, reason="survival.death_unrecoverable", detail="the world model reports the items gone", margin_ticks=margin)
    if remaining_ticks is not None:
        remaining: int | None = remaining_ticks
    elif now_tick is not None:
        remaining = death.remaining_at(now_tick)
    else:
        remaining = death.despawn_ticks_remaining
    if remaining is None:
        return CorpseRunPlan(feasible=False, reason="survival.corpse_deadline", detail="despawn time unknown (fail closed)", margin_ticks=margin)
    legs: list[TravelLeg] = []
    if here_dim is death.dimension:
        d, t = walk_ticks(here, death.pos, speed_bps=speed_bps, detour=detour)
        legs.append(TravelLeg(kind="walk", dimension=here_dim, start=here, end=death.pos, blocks=d, ticks=t, runs_clock=True))
    elif here_dim is Dimension.OVERWORLD and death.dimension is Dimension.NETHER:
        if ow_portal is None or nether_portal is None:
            return CorpseRunPlan(feasible=False, reason="survival.travel_failed", detail="no known portal pair to the Nether", remaining_ticks=remaining, margin_ticks=margin)
        d1, t1 = walk_ticks(here, ow_portal, speed_bps=speed_bps, detour=detour)
        d2, t2 = walk_ticks(nether_portal, death.pos, speed_bps=speed_bps, detour=detour)
        legs.append(TravelLeg(kind="walk", dimension=Dimension.OVERWORLD, start=here, end=ow_portal, blocks=d1, ticks=t1, runs_clock=not nether_frozen))
        legs.append(TravelLeg(kind="portal", dimension=Dimension.OVERWORLD, start=ow_portal, end=nether_portal, blocks=0.0, ticks=portal_ticks, runs_clock=not nether_frozen))
        legs.append(TravelLeg(kind="walk", dimension=Dimension.NETHER, start=nether_portal, end=death.pos, blocks=d2, ticks=t2, runs_clock=True))
    elif here_dim is Dimension.NETHER and death.dimension is Dimension.OVERWORLD:
        if ow_portal is None or nether_portal is None:
            return CorpseRunPlan(feasible=False, reason="survival.travel_failed", detail="no known portal pair to the Overworld", remaining_ticks=remaining, margin_ticks=margin)
        d1, t1 = walk_ticks(here, nether_portal, speed_bps=speed_bps, detour=detour)
        d2, t2 = walk_ticks(ow_portal, death.pos, speed_bps=speed_bps, detour=detour)
        legs.append(TravelLeg(kind="walk", dimension=Dimension.NETHER, start=here, end=nether_portal, blocks=d1, ticks=t1, runs_clock=True))
        legs.append(TravelLeg(kind="portal", dimension=Dimension.NETHER, start=nether_portal, end=ow_portal, blocks=0.0, ticks=portal_ticks, runs_clock=True))
        legs.append(TravelLeg(kind="walk", dimension=Dimension.OVERWORLD, start=ow_portal, end=death.pos, blocks=d2, ticks=t2, runs_clock=True))
    else:
        return CorpseRunPlan(feasible=False, reason="survival.travel_failed", detail=f"no route from {here_dim.value} to {death.dimension.value}", remaining_ticks=remaining, margin_ticks=margin)
    travel = sum(leg.ticks for leg in legs)
    clock = sum(leg.ticks for leg in legs if leg.runs_clock) + pickup_ticks
    plan = CorpseRunPlan(feasible=True, reason="core.ok", legs=tuple(legs), remaining_ticks=remaining, margin_ticks=margin, pickup_ticks=pickup_ticks, travel_ticks=travel, clock_ticks=clock)
    slack = plan.slack_ticks
    if slack is None or slack < 0:
        return plan.model_copy(update={"feasible": False, "reason": "survival.corpse_deadline", "detail": f"needs {clock} loaded ticks + {margin} margin, {remaining} left"})
    return plan


class DespawnClock:
    """The pessimistic loaded-time clock of one death point, advanced by the corpse run itself.

    The world model's live figure is preferred whenever the view carries it; between views
    this integrates elapsed IGT ticks, except Overworld time for a Nether death when the
    freeze fact holds.
    """

    def __init__(self, remaining: int, death_dim: Dimension, *, nether_frozen: bool, start_tick: int) -> None:
        self.remaining = remaining
        self.death_dim = death_dim
        self.nether_frozen = nether_frozen
        self._last = start_tick

    def runs_in(self, here: Dimension | None) -> bool:
        if here is None:
            return True
        return not (self.death_dim is Dimension.NETHER and here is Dimension.OVERWORLD and self.nether_frozen)

    def advance(self, now_tick: int, here: Dimension | None, live: int | None = None) -> int:
        dt = max(0, now_tick - self._last)
        self._last = now_tick
        if self.runs_in(here):
            self.remaining -= dt
        if live is not None:
            self.remaining = min(self.remaining, live)
        return self.remaining

    def time_left_after(self, travel_ticks_in_dim: int, margin_ticks: int) -> int:
        return self.remaining - travel_ticks_in_dim - margin_ticks
