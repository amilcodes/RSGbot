"""The ``endgame.*`` signals: payloads, trackers and coordinate-book reads.

Skills cannot write ``WorldView.extras`` (only the WorldModel builds views; see the core
change request of docs/modules/skills_survival.md and of this module's notes), so the
endgame skills publish ``endgame.*`` events and the trackers here turn them, and the views
themselves, into extras readings for whoever builds the view. Each provider has a ``key``
and ``reading_for(view) -> Reading | None`` (the ``ExtrasProvider`` shape requested from core).

==========================  ==========================  ==================  ===============================
key                         payload                     provenance          readers
==========================  ==========================  ==================  ===============================
endgame.dragon              gates ``DragonState``       CALCULATED          gates (perched-only, first perch,
                                                                            jump, pillar, bed, camera)
endgame.crystals_alive      ``int``                     CALCULATED          gates (perched-only, bed)
endgame.bed_cover           gates ``BedCover``          the F3 reading's    gate.bed.outside_overworld exception
endgame.pillar_climb        gates ``PillarClimb``       LEDGER              caged-crystal exception
endgame.aim_target          gates ``AimTarget``         the F3 reading's    camera-down exception
endgame.dig                 ``DigState``                CALCULATED          supervisor.bedrock_without_stone_bricks
endgame.portal_frames       ``PortalFrames``            CALCULATED          supervisor.frames_filled_but_one, INV-B
endgame.stronghold_search   ``StrongholdSearch``        CALCULATED          supervisor.dfs_depth_exceeds
endgame.arrival             ``EndArrivalState``         CALCULATED          supervisor.platform_gap / _buried
==========================  ==========================  ==================  ===============================

The supervisor payloads are mirrored here field for field (``DigState``, ``PortalFrames``,
``StrongholdSearch``, ``EndArrivalState`` = the supervisor's ``EndArrival``), because a skill
module may not import the supervisor; tests check the shapes match.

:class:`DragonTracker` owns the perched / flying decision: a ``perched`` / ``flying`` /
``dying`` detection tag wins; an untagged dragon is PERCHED only when its body is seen over
the exit bowl and still for ``still_ticks``; the boss bar at zero means DYING; a dragon that
was dying and is gone (no detection, no boss bar) after the death animation is DEAD. Unknown
stays unknown (no reading), never "flying".
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.events import Event, EventBus
from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus
from rsg.core.observation import Detection, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Facing, Vec3, wrap_degrees
from rsg.core.worldview import WorldView
from rsg.gates.signals import (
    EXTRA_AIM_TARGET,
    EXTRA_BED_COVER,
    EXTRA_CRYSTALS_ALIVE,
    EXTRA_DRAGON,
    EXTRA_PILLAR_CLIMB,
    AimTarget,
    BedCover,
    DragonMode,
    DragonState,
    PillarClimb,
)

from .events import (
    AimTargetSet,
    ArrivalClassified,
    BedCoverCleared,
    BedCoverRead,
    CrystalDestroyed,
    CrystalsCounted,
    DigProgress,
    PillarClimbSetup,
    PortalActivated,
    PortalFramesRead,
    RoomVisited,
)

if TYPE_CHECKING:  # pragma: no cover
    from .facts import EndgameFacts

EXTRA_DIG = "endgame.dig"
EXTRA_PORTAL_FRAMES = "endgame.portal_frames"
EXTRA_STRONGHOLD_SEARCH = "endgame.stronghold_search"
EXTRA_END_ARRIVAL = "endgame.arrival"
TRACKER_SOURCE = "skills.endgame.signals"

DRAGON_CLASSES = ("entity.minecraft.ender_dragon", "hitbox.dragon")
DRAGON_BODY = "entity.minecraft.ender_dragon"
DRAGON_HEAD = "hitbox.dragon.head"
CRYSTAL_CLASS = "entity.minecraft.end_crystal"
BREATH_CLASS = "hazard.dragon_breath"
TAG_PERCHED = "perched"
TAG_FLYING = "flying"
TAG_DYING = "dying"


# --- supervisor payload mirrors ----------------------------------------------------------------------------


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DigState(_Payload):
    """``endgame.dig`` (mirror of ``rsg.supervisor.signals.DigState``)."""

    bedrock_reached: bool
    stone_bricks_seen: bool


class PortalFrames(_Payload):
    """``endgame.portal_frames`` (mirror of ``rsg.supervisor.signals.PortalFrames``)."""

    visible: bool
    filled: int | None = Field(default=None, ge=0)
    total: int | None = Field(default=None, ge=1)


class StrongholdSearch(_Payload):
    """``endgame.stronghold_search`` (mirror of ``rsg.supervisor.signals.StrongholdSearch``)."""

    depth_rooms: int = Field(ge=0)


class EndArrivalState(_Payload):
    """``endgame.arrival`` (mirror of ``rsg.supervisor.signals.EndArrival``)."""

    kind: Literal["open", "gap", "overhang", "buried"]


SUPERVISOR_PAYLOAD_MIRRORS: dict[str, type[BaseModel]] = {
    EXTRA_DIG: DigState,
    EXTRA_PORTAL_FRAMES: PortalFrames,
    EXTRA_STRONGHOLD_SEARCH: StrongholdSearch,
    EXTRA_END_ARRIVAL: EndArrivalState,
}


# --- event-fed signals --------------------------------------------------------------------------------------


@dataclass
class _Latest:
    payload: Any
    tick: int | None
    provenance: Provenance
    confidence: float = 0.95


class EndgameSignals:
    """Event-fed extras readings of the endgame skills (all keys but ``endgame.dragon``).

    ``attach(bus)`` subscribes to the ``endgame.*`` events; ``reading(key, view)`` returns the
    reading for one key (``None`` when nothing is known or the value is older than
    ``max_age_ticks`` for the situational keys), and :meth:`providers` gives one
    ``ExtrasProvider``-shaped object per key for a view builder.
    """

    SITUATIONAL = (EXTRA_BED_COVER, EXTRA_AIM_TARGET)

    def __init__(self, *, max_age_ticks: int = 200, situational_age_ticks: int = 40) -> None:
        self.max_age_ticks = max_age_ticks
        self.situational_age_ticks = situational_age_ticks
        self._latest: dict[str, _Latest] = {}

    def attach(self, bus: EventBus) -> None:
        bus.subscribe(self.on_event)

    def on_event(self, ev: Event) -> None:
        t = getattr(ev, "tick", None)
        if isinstance(ev, DigProgress):
            self._latest[EXTRA_DIG] = _Latest(DigState(bedrock_reached=ev.bedrock_reached, stone_bricks_seen=ev.stone_bricks_seen), t, Provenance.CALCULATED)
        elif isinstance(ev, PortalFramesRead):
            self._latest[EXTRA_PORTAL_FRAMES] = _Latest(PortalFrames(visible=ev.visible, filled=ev.filled, total=ev.total), t, Provenance.CALCULATED)
        elif isinstance(ev, PortalActivated):
            prev = self._latest.get(EXTRA_PORTAL_FRAMES)
            total = prev.payload.total if prev is not None and prev.payload.total else None
            self._latest[EXTRA_PORTAL_FRAMES] = _Latest(PortalFrames(visible=True, filled=total, total=total), t, Provenance.CALCULATED)
        elif isinstance(ev, RoomVisited):
            self._latest[EXTRA_STRONGHOLD_SEARCH] = _Latest(StrongholdSearch(depth_rooms=ev.depth_below_five_way), t, Provenance.CALCULATED)
        elif isinstance(ev, ArrivalClassified):
            self._latest[EXTRA_END_ARRIVAL] = _Latest(EndArrivalState(kind=ev.arrival), t, Provenance.CALCULATED)  # type: ignore[arg-type]
        elif isinstance(ev, CrystalsCounted):
            if ev.complete:
                self._latest[EXTRA_CRYSTALS_ALIVE] = _Latest(int(ev.alive), t, Provenance.CALCULATED)
        elif isinstance(ev, CrystalDestroyed):
            prev = self._latest.get(EXTRA_CRYSTALS_ALIVE)
            if prev is not None and isinstance(prev.payload, int) and prev.payload > 0:
                self._latest[EXTRA_CRYSTALS_ALIVE] = _Latest(prev.payload - 1, t, Provenance.CALCULATED)
        elif isinstance(ev, BedCoverRead):
            prov = Provenance(ev.provenance)
            self._latest[EXTRA_BED_COVER] = _Latest(BedCover(block_id=ev.block_id, between_player_and_pillow=ev.between_player_and_pillow), t, prov)
        elif isinstance(ev, BedCoverCleared):
            self._latest.pop(EXTRA_BED_COVER, None)
        elif isinstance(ev, PillarClimbSetup):
            self._latest[EXTRA_PILLAR_CLIMB] = _Latest(PillarClimb(water_at_base=ev.water_at_base), t, Provenance.LEDGER)
        elif isinstance(ev, AimTargetSet):
            prov = Provenance(ev.provenance)
            self._latest[EXTRA_AIM_TARGET] = _Latest(AimTarget(ev.target), t, prov)

    def payload(self, key: str) -> Any | None:
        lt = self._latest.get(key)
        return None if lt is None else lt.payload

    def reading(self, key: str, view: WorldView | None = None, *, now_tick: int | None = None) -> Reading[Any] | None:
        lt = self._latest.get(key)
        if lt is None:
            return None
        now = now_tick if now_tick is not None else (view.clock.igt_ticks if view is not None else None)
        limit = self.situational_age_ticks if key in self.SITUATIONAL else None
        if limit is not None and now is not None and lt.tick is not None and now - lt.tick > limit:
            return None
        if isinstance(lt.payload, BaseModel):
            value: Any = lt.payload.model_dump(mode="json")
        elif isinstance(lt.payload, AimTarget):
            value = lt.payload.value
        else:
            value = lt.payload
        stamp = view.stamp if view is not None else Stamp(tick=now)
        return Reading.ok(value, provenance=lt.provenance, stamp=stamp, source=TRACKER_SOURCE, confidence=lt.confidence)

    def providers(self) -> list["_KeyProvider"]:
        keys = (EXTRA_DIG, EXTRA_PORTAL_FRAMES, EXTRA_STRONGHOLD_SEARCH, EXTRA_END_ARRIVAL, EXTRA_CRYSTALS_ALIVE, EXTRA_BED_COVER, EXTRA_PILLAR_CLIMB, EXTRA_AIM_TARGET)
        return [_KeyProvider(k, self) for k in keys]


@dataclass(frozen=True)
class _KeyProvider:
    key: str
    signals: EndgameSignals

    def reading_for(self, view: WorldView) -> Reading[Any] | None:
        return self.signals.reading(self.key, view)


# --- the dragon tracker -------------------------------------------------------------------------------------


def dragon_detections(dets: tuple[Detection, ...] | list[Detection] | None) -> list[Detection]:
    return [d for d in (dets or ()) if d.cls.startswith(DRAGON_CLASSES)]


@dataclass
class _DragonMemory:
    mode: DragonMode | None = None
    mode_tick: int | None = None
    last_seen_tick: int | None = None
    body_track: list[tuple[int, Vec3]] = field(default_factory=list)
    perches_completed: int = 0
    distance: float | None = None
    dying_since: int | None = None


class DragonTracker:
    """Owns the dragon's perched / flying / dying / dead decision (``endgame.dragon``).

    Feed it every view (``observe(view)``, or ``reading_for(view)`` which observes first).
    Body positions are estimated from the detection bearing, pitch and distance; the
    decision rules are in the module docstring.
    """

    key = EXTRA_DRAGON

    PERCH_MARGIN_BLOCKS = 3.0
    """A still body within the exit bowl radius plus this margin of the fountain axis is perched
    (the head reaches over the bowl's rim; the same rule as :func:`~.dragon.read_dragon`)."""

    def __init__(
        self,
        *,
        fountain_xz: tuple[float, float],
        eye_height: float,
        death_animation_ticks: int,
        perch_radius_blocks: float,
        still_ticks: int = 10,
        still_blocks: float = 0.6,
        memory_ticks: int = 40,
    ) -> None:
        """Game numbers (the fountain, the eye height, the death animation, the bowl) are
        required: use :meth:`from_facts`. ``still_*`` and ``memory_ticks`` are tuning."""
        self.fountain_xz = fountain_xz
        self.perch_radius = perch_radius_blocks
        self.still_ticks = still_ticks
        self.still_blocks = still_blocks
        self.memory_ticks = memory_ticks
        self.death_animation_ticks = death_animation_ticks
        self.eye_height = eye_height
        self.m = _DragonMemory()

    @classmethod
    def from_facts(cls, efacts: "EndgameFacts", **tuning: Any) -> "DragonTracker":
        """A tracker whose game numbers come from the facts: the fountain (``end.exit_portal``),
        the bowl radius, the eye height (motor ``player.eye_height``) and the death animation
        (``dragon.death_animation_ticks``). ``tuning``: ``still_ticks``, ``still_blocks``,
        ``memory_ticks``."""
        return cls(
            fountain_xz=efacts.exit_center_xz,
            eye_height=efacts.eye_height,
            death_animation_ticks=efacts.death_animation_ticks,
            perch_radius_blocks=efacts.exit_bowl_radius + cls.PERCH_MARGIN_BLOCKS,
            **tuning,
        )

    # -- estimation -------------------------------------------------------------------------------------
    def _position(self, view: WorldView, d: Detection) -> Vec3 | None:
        pos = view.position.value_or_none()
        f = view.facing.value_or_none()
        if pos is None or f is None or d.distance_est is None:
            return None
        yaw = d.world_yaw if d.world_yaw is not None else (f.yaw + (d.yaw_offset_deg or 0.0))
        pitch = f.pitch + (d.pitch_offset_deg or 0.0)
        dv = Facing(wrap_degrees(yaw), max(-90.0, min(90.0, pitch))).direction()
        eye = Vec3(pos.x, pos.y + self.eye_height, pos.z)
        return Vec3(eye.x + dv.x * d.distance_est, eye.y + dv.y * d.distance_est, eye.z + dv.z * d.distance_est)

    def _set_mode(self, mode: DragonMode, tick: int | None) -> None:
        prev = self.m.mode
        if prev is DragonMode.PERCHED and mode is DragonMode.FLYING:
            self.m.perches_completed += 1
        if mode is DragonMode.DYING and self.m.dying_since is None:
            self.m.dying_since = tick
        if mode is not prev:
            self.m.mode_tick = tick
        self.m.mode = mode

    def observe(self, view: WorldView) -> DragonState | None:
        tick = view.clock.igt_ticks
        dim = view.dimension.value_or_none()
        if dim is not None and dim is not Dimension.END:
            return self.state(tick)
        dets_r = view.detections.value_or_none()
        boss = view.bossbar.value_or_none()
        dets = dragon_detections(dets_r)
        if boss is not None and boss.fraction <= 0.0:
            self._set_mode(DragonMode.DYING, tick)
        if dets:
            self.m.last_seen_tick = tick
            tags = {t for d in dets for t in d.tags}
            body = next((d for d in dets if d.cls == DRAGON_BODY), dets[0])
            if body.distance_est is not None:
                self.m.distance = float(body.distance_est)
            p = self._position(view, body)
            if p is not None:
                self.m.body_track.append((tick, p))
                self.m.body_track = [(t, q) for t, q in self.m.body_track if tick - t <= max(self.still_ticks * 4, 40)]
            if TAG_DYING in tags:
                self._set_mode(DragonMode.DYING, tick)
            elif self.m.mode is DragonMode.DYING:
                pass  # stays dying until it is gone
            elif TAG_FLYING in tags:
                self._set_mode(DragonMode.FLYING, tick)
            elif TAG_PERCHED in tags:
                self._set_mode(DragonMode.PERCHED, tick)
            else:
                still = self._still_over_fountain(tick)
                if still is True:
                    self._set_mode(DragonMode.PERCHED, tick)
                elif still is False:
                    self._set_mode(DragonMode.FLYING, tick)
        elif self.m.mode is DragonMode.DYING and boss is None and self.m.dying_since is not None and tick - self.m.dying_since >= self.death_animation_ticks:
            self._set_mode(DragonMode.DEAD, tick)
        return self.state(tick)

    def _still_over_fountain(self, tick: int) -> bool | None:
        tr = [(t, q) for t, q in self.m.body_track if tick - t <= self.still_ticks * 2]
        if not tr:
            return None
        t_last, q_last = tr[-1]
        over = math.hypot(q_last.x - self.fountain_xz[0], q_last.z - self.fountain_xz[1]) <= self.perch_radius
        if not over:
            return False
        old = [q for t, q in tr if t_last - t >= self.still_ticks]
        if not old:
            return None
        moved = max(q.distance(q_last) for q in old)
        return moved <= self.still_blocks

    def state(self, tick: int | None = None) -> DragonState | None:
        m = self.m
        if m.mode is None:
            return None
        stale = tick is not None and m.last_seen_tick is not None and tick - m.last_seen_tick > self.memory_ticks
        if stale and m.mode in (DragonMode.PERCHED, DragonMode.FLYING):
            return None  # out of sight too long: unknown, never assumed
        return DragonState(mode=m.mode, distance_blocks=m.distance if not stale else None, perches_completed=m.perches_completed)

    def reading_for(self, view: WorldView) -> Reading[Any] | None:
        st = self.observe(view)
        if st is None:
            return None
        return Reading.ok(st.model_dump(mode="json"), provenance=Provenance.CALCULATED, stamp=view.stamp, source=TRACKER_SOURCE + ".dragon", confidence=0.9)


# --- coordinate-book reads -----------------------------------------------------------------------------------


def entries(view: WorldView, kind: CoordKind, dimension: Dimension | None = None, *, include_proposed: bool = True) -> list[CoordEntry]:
    """Entries of ``kind`` (accepted, and our own proposals unless ``include_proposed=False``)."""
    return [e for e in view.coords.query(kind, dimension, include_proposed=include_proposed) if e.status is not EntryStatus.RETIRED]


def latest_entry(view: WorldView, kind: CoordKind, dimension: Dimension | None = None) -> CoordEntry | None:
    es = entries(view, kind, dimension)
    return max(es, key=lambda e: (e.stamp.tick if e.stamp.tick is not None else -1, e.stamp.wall)) if es else None


def active_respawn(view: WorldView) -> CoordEntry | None:
    """Latest message-confirmed BED_SPAWN not flagged inactive."""
    beds = [e for e in view.coords.query(CoordKind.BED_SPAWN) if e.attrs.get("confirmed_by_message") is True and e.attrs.get("active", True) is not False]
    return max(beds, key=lambda e: e.stamp.wall) if beds else None


__all__ = [
    "BREATH_CLASS",
    "CRYSTAL_CLASS",
    "DRAGON_BODY",
    "DRAGON_CLASSES",
    "DRAGON_HEAD",
    "DigState",
    "DragonTracker",
    "EXTRA_AIM_TARGET",
    "EXTRA_BED_COVER",
    "EXTRA_CRYSTALS_ALIVE",
    "EXTRA_DIG",
    "EXTRA_DRAGON",
    "EXTRA_END_ARRIVAL",
    "EXTRA_PILLAR_CLIMB",
    "EXTRA_PORTAL_FRAMES",
    "EXTRA_STRONGHOLD_SEARCH",
    "EndArrivalState",
    "EndgameSignals",
    "PortalFrames",
    "SUPERVISOR_PAYLOAD_MIRRORS",
    "StrongholdSearch",
    "active_respawn",
    "dragon_detections",
    "entries",
    "latest_entry",
]
