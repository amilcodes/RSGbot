"""Namespaced events the Nether skills publish (``nether.*`` kinds).

They are the run log's record of what was found, built, bartered and fought, and the input of
:class:`~rsg.skills.nether.signals.NetherSignals`, which turns them into the extras readings
the gates and the supervisor read (``nether.blaze_bunker``, ``nether.bastion_type``,
``nether.search_progress``, ``nether.bastion_gold``). Payloads are plain types (the event log
is JSONL). Nothing here is ground truth: every field is what the skill observed or computed
from observations.
"""

from __future__ import annotations

from typing import ClassVar

from rsg.core.events import Event

Triple = tuple[int, int, int]


class PortalWalled(Event):
    """The faces of the arrival portal were closed with blast-resistant blocks (one doorway left)."""

    kind: ClassVar[str] = "nether.portal_walled"
    skill: str
    dimension: str
    portal_cell: Triple
    axis: str  # "x" | "z": the axis the portal plane runs along
    doorway: tuple[Triple, ...]
    placed: int
    unplaced: tuple[Triple, ...] = ()
    materials: tuple[str, ...] = ()  # the block ids the walls were seen placed with (ghast-proof only)


class StructureSignal(Event):
    """A structure (or biome) bearing found by a search probe."""

    kind: ClassVar[str] = "nether.structure_signal"
    skill: str
    structure: str  # "bastion" | "fortress" | "warped_forest" | "spawner"
    method: str  # "detection" | "entity_counter" | "pie_chart" | "biome_line"
    from_pos: tuple[float, float, float]
    bearing_yaw: float | None
    distance_est: float | None
    signal: float | None = None
    confidence: float
    entry_id: str | None = None


class SearchProgress(Event):
    """Where the quadrant search stands (the ``nether.search_progress`` signal)."""

    kind: ClassVar[str] = "nether.search_progress"
    skill: str
    quadrants_searched: int
    probe_points: int
    exhausted: bool
    found: tuple[str, ...] = ()


class BastionClassified(Event):
    """A bastion's type decided (or not) from outside."""

    kind: ClassVar[str] = "nether.bastion_classified"
    skill: str
    bastion_type: str  # a bastion.types value, or "unknown"
    confident: bool
    rampart_count: int | None
    has_bridge: bool | None
    candidates: tuple[str, ...] = ()
    bearing_yaw: float | None = None
    entry_id: str | None = None
    confidence: float | None = None  # the pooled detection confidence the call rests on


class GoldMined(Event):
    """Gold taken from a bastion or from ore (verified by inventory counts)."""

    kind: ClassVar[str] = "nether.gold_mined"
    skill: str
    source: str  # "chalice" | "reachable" | "ore"
    gold_blocks: int
    nuggets: int
    ingots_remaining_est: int | None
    exhausted: bool


class BoothBuilt(Event):
    """The barter booth was closed around the player (verified cell by cell)."""

    kind: ClassVar[str] = "nether.booth_built"
    skill: str
    dimension: str
    cell: Triple
    nook: Triple | None
    window: Triple
    placed: int


class BarterProgress(Event):
    """One barter batch (dropped ingots and what was observed afterwards)."""

    kind: ClassVar[str] = "nether.barter_progress"
    skill: str
    ingots_dropped: int
    ingots_total: int
    admiring_seen: int
    pearls_known: int | None
    gold_left: int | None
    exhausted: bool = False


class BunkerBuilt(Event):
    """The spawner bunker was built and verified (the ``nether.blaze_bunker`` signal while inside)."""

    kind: ClassVar[str] = "nether.bunker_built"
    skill: str
    dimension: str
    spawner: Triple
    fight_cell: Triple
    nook: Triple | None
    window: Triple
    doorway_width_blocks: int
    doorway_height_blocks: float
    spawner_distance_blocks: float
    placed: int
    verified_tick: int | None = None


class BunkerLeft(Event):
    """The player left the spawner bunker (by the covered route it came in by, reversed)."""

    kind: ClassVar[str] = "nether.bunker_left"
    skill: str
    dimension: str
    fight_cell: Triple
    route: tuple[tuple[float, float, float], ...] = ()  # the waypoints walked out, in order


class FightProgress(Event):
    """Blaze (or enderman) fight counters, as observed."""

    kind: ClassVar[str] = "nether.fight_progress"
    skill: str
    mob: str
    kills_observed: int
    swings: int
    hides: int
    drops_held: int | None


class LeftNether(Event):
    kind: ClassVar[str] = "nether.left_nether"
    skill: str
    portal: tuple[float, float, float]
    dimension_after: str


__all__ = [
    "BarterProgress",
    "BastionClassified",
    "BoothBuilt",
    "BunkerBuilt",
    "BunkerLeft",
    "FightProgress",
    "GoldMined",
    "LeftNether",
    "PortalWalled",
    "SearchProgress",
    "StructureSignal",
]
