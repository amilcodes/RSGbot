"""Namespaced events the survival skills publish (``survival.*`` kinds).

They are the run log's record of what was built, banked and recovered, and the input of
:class:`~rsg.skills.survival.signals.ShelterTracker`, which turns ``survival.shelter_built``
and ``survival.shelter_opened`` into the ``survival.enclosure`` signal the gates and the
supervisor read. Payloads are plain types (the event log is JSONL).
"""

from __future__ import annotations

from typing import Any, ClassVar

from rsg.core.events import Event

Triple = tuple[int, int, int]


class ShelterBuilt(Event):
    """A shelter was closed around the player and verified cell by cell."""

    kind: ClassVar[str] = "survival.shelter_built"
    skill: str
    dimension: str
    center: Triple
    interior_min: Triple
    interior_max: Triple
    interior_width_blocks: int
    interior_height_blocks: int
    wall_thickness_blocks: int
    roofed: bool
    walled_in: bool
    placed: int
    broken: int
    pillar: Triple | None = None
    verified_tick: int | None = None
    ghast_proof: bool | None = None
    """Every wall and roof cell survives ghast fireballs (fact ``ghast.min_unbreakable_blast_resistance``)."""


class ShelterOpened(Event):
    """The shelter was opened (a doorway broken); it no longer seals the player in."""

    kind: ClassVar[str] = "survival.shelter_opened"
    skill: str
    dimension: str
    center: Triple
    opening: tuple[Triple, ...]


class BedClicked(Event):
    """A bed was clicked; ``message_key`` is the chat message read afterwards (lang key)."""

    kind: ClassVar[str] = "survival.bed_clicked"
    skill: str
    bed: Triple
    message_keys: tuple[str, ...]
    respawn_confirmed: bool
    slept: bool = False
    day_before: int | None = None
    day_after: int | None = None
    """F3 day counter before the click and after the sleep (``slept``: it advanced). The skill
    does not write the GameClock; the clock's owner may call ``on_slept`` from this event."""


class BedPickedUp(Event):
    """A placed bed was broken and taken back; a respawn point there is no longer valid."""

    kind: ClassVar[str] = "survival.bed_picked_up"
    skill: str
    bed: Triple
    dimension: str


class ChestBuilt(Event):
    """A bank or spare-kit chest was placed (and, for a bank, sealed)."""

    kind: ClassVar[str] = "survival.chest_built"
    skill: str
    purpose: str  # "bank" | "spare_kit"
    dimension: str
    pos: Triple
    sealed: bool
    contents: dict[str, int]
    respawn_entry_id: str | None = None
    access_face: str | None = None


class ItemsBanked(Event):
    kind: ClassVar[str] = "survival.items_banked"
    skill: str
    chest: Triple
    deposited: dict[str, int]
    kept: dict[str, int]


class ItemsRetrieved(Event):
    kind: ClassVar[str] = "survival.items_retrieved"
    skill: str
    chest: Triple
    taken: dict[str, int]
    resealed: bool


class CorpseRunPlanned(Event):
    """The corpse-run plan against the despawn clock (planning only, no observation)."""

    kind: ClassVar[str] = "survival.corpse_run_planned"
    feasible: bool
    reason: str
    cause: str
    death_dimension: str | None
    travel_ticks: int | None
    clock_ticks: int | None
    remaining_ticks: int | None
    margin_ticks: int
    slack_ticks: int | None


class ItemsRecovered(Event):
    kind: ClassVar[str] = "survival.items_recovered"
    recovered: dict[str, int]
    missing: dict[str, int]
    death_entry_id: str | None = None


class ThreatAssessed(Event):
    """The threat response decided (and possibly resolved) a heard or seen threat.

    The supervisor reads it by kind (it imports nothing from the skills): ``follow_up_skill``
    with its params is offered next as an advisory (a fight runs as its own skill call so the
    gates can remove it, e.g. near lava), ``fallback_skill`` replaces the follow-up when a gate
    removes it, and ``resolved`` with ``quiet_classes`` opens a quiet window for those classes'
    presence alarms (``AlarmWatchdog.suppress``)."""

    kind: ClassVar[str] = "survival.threat_assessed"
    skill: str
    row: str
    act: str
    mob_class: str | None = None
    status: str = "unlocalised"
    bearing: float | None = None
    distance: float | None = None
    count: int = 0
    follow_up_skill: str | None = None
    follow_up_params: dict[str, Any] = {}
    fallback_skill: str | None = None
    fallback_params: dict[str, Any] = {}
    resolved: bool = False
    quiet_classes: tuple[str, ...] = ()
    quiet_s: float | None = None
    """Quiet window asked for (a walled-off mob may keep groaning behind the wall); None: the supervisor's default."""
    detail: str = ""
