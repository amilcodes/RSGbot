"""Namespaced events the endgame skills publish (``endgame.*`` kinds).

They are the run log's record of every throw, estimate, dig, room, frame, arrival, crystal,
swing and bed, and the input of :class:`~rsg.skills.endgame.signals.EndgameSignals`, which
turns them into the ``endgame.*`` extras readings the gates (``endgame.bed_cover``,
``endgame.pillar_climb``, ``endgame.aim_target``) and the supervisor (``endgame.dig``,
``endgame.portal_frames``, ``endgame.stronghold_search``, ``endgame.arrival``) read. Payloads
are plain types (the event log is JSONL). Each event carries the IGT tick of the observation
it reports (``tick``) so a tracker can age it out.
"""

from __future__ import annotations

from typing import ClassVar

from rsg.core.events import Event

Triple = tuple[int, int, int]
Pair = tuple[float, float]


class _EndgameEvent(Event):
    skill: str
    tick: int | None = None


class EyeMeasured(_EndgameEvent):
    """An eye was thrown and measured: aligned on at the alignment FOV with its F3 yaw read, or
    (``yaw`` None) only its behaviour seen."""

    kind: ClassVar[str] = "endgame.eye_measured"
    throw_id: int | None
    position: tuple[float, float, float]
    yaw: float | None  # None: a behaviour-only throw (rising / sinking seen, never aligned on)
    sigma_deg: float
    residual_deg: float | None
    behaviour: str  # rising | sinking | unknown
    outcome: str  # dropped | shattered | in_flight | unknown
    fov_verified: bool


class StrongholdEstimated(_EndgameEvent):
    """The Bayesian / two-ray solution after the latest throw."""

    kind: ClassVar[str] = "endgame.stronghold_estimated"
    chunk: tuple[int, int]
    target: Pair
    dig_at: Pair
    probability: float
    spread_blocks: float
    throws: int
    method: str
    two_ray: Pair | None = None


class DigProgress(_EndgameEvent):
    """State of the staircase dig toward the stronghold (the supervisor's ``endgame.dig``)."""

    kind: ClassVar[str] = "endgame.dig_progress"
    bedrock_reached: bool
    stone_bricks_seen: bool
    feet_y: int | None
    result: str  # digging | opening | stronghold | bedrock | blocked


class RoomVisited(_EndgameEvent):
    """A stronghold room was entered and scanned during the depth-first search."""

    kind: ClassVar[str] = "endgame.room_visited"
    room_id: int
    parent_id: int | None
    depth: int
    depth_below_five_way: int
    exits: int
    kind_hint: str
    center: tuple[float, float, float]


class PortalFramesRead(_EndgameEvent):
    """The End portal frame ring as read in the portal room."""

    kind: ClassVar[str] = "endgame.portal_frames_read"
    visible: bool
    filled: int | None
    total: int | None
    center: Triple | None


class PortalActivated(_EndgameEvent):
    kind: ClassVar[str] = "endgame.portal_activated"
    center: Triple | None


class ArrivalClassified(_EndgameEvent):
    """The End arrival platform's situation (the supervisor's ``endgame.arrival``)."""

    kind: ClassVar[str] = "endgame.arrival_classified"
    arrival: str  # open | gap | overhang | buried


class CrystalsCounted(_EndgameEvent):
    """Crystals still standing, as counted by the crystal skills (``endgame.crystals_alive``)."""

    kind: ClassVar[str] = "endgame.crystals_counted"
    alive: int
    destroyed_total: int
    complete: bool  # every pillar top was looked at


class CrystalDestroyed(_EndgameEvent):
    kind: ClassVar[str] = "endgame.crystal_destroyed"
    bearing: float
    caged: bool
    shots: int


class BedCoverRead(_EndgameEvent):
    """The block between the player and the bed pillow, read off the F3 targeted-block line."""

    kind: ClassVar[str] = "endgame.bed_cover_read"
    block_id: str
    between_player_and_pillow: bool
    pillow: Triple | None
    cover: Triple | None
    provenance: str  # the F3 reading's provenance (the gate accepts observational readings only)


class BedCoverCleared(_EndgameEvent):
    """The perch-bed set-up ended (bed used or abandoned): the cover reading no longer holds."""

    kind: ClassVar[str] = "endgame.bed_cover_cleared"


class PillarClimbSetup(_EndgameEvent):
    """Water at the base of the caged-pillar climb, verified by the targeted fluid."""

    kind: ClassVar[str] = "endgame.pillar_climb"
    water_at_base: bool
    water_cell: Triple | None


class AimTargetSet(_EndgameEvent):
    """What the crosshair is held on (``endgame.aim_target``: none, end_crystal, dragon_head)."""

    kind: ClassVar[str] = "endgame.aim_target"
    target: str
    provenance: str  # the reading that confirmed the crosshair (detection / F3)


class PerchSwing(_EndgameEvent):
    """One full-cooldown axe swing at a perched dragon's head, with the boss-bar change."""

    kind: ClassVar[str] = "endgame.perch_swing"
    fraction_before: float | None
    fraction_after: float | None


class ExitPortalEntered(_EndgameEvent):
    kind: ClassVar[str] = "endgame.exit_portal_entered"
    credits_seen: bool


ENDGAME_EVENTS: tuple[type[Event], ...] = (
    EyeMeasured,
    StrongholdEstimated,
    DigProgress,
    RoomVisited,
    PortalFramesRead,
    PortalActivated,
    ArrivalClassified,
    CrystalsCounted,
    CrystalDestroyed,
    BedCoverRead,
    BedCoverCleared,
    PillarClimbSetup,
    AimTargetSet,
    PerchSwing,
    ExitPortalEntered,
)

__all__ = [
    "ENDGAME_EVENTS",
    "AimTargetSet",
    "ArrivalClassified",
    "BedCoverCleared",
    "BedCoverRead",
    "CrystalDestroyed",
    "CrystalsCounted",
    "DigProgress",
    "ExitPortalEntered",
    "EyeMeasured",
    "PerchSwing",
    "PillarClimbSetup",
    "PortalActivated",
    "PortalFramesRead",
    "RoomVisited",
    "StrongholdEstimated",
]
