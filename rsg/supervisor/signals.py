"""The signal contract: what the supervisor's predicates read, and from whom.

Most supervisor predicates read core fields (dimension, F3, HUD, screen, eye track,
detections), the ledgers (inventory, coordinate book, milestones) and the gates' extras
keys (``survival.enclosure``, ``worldmodel.armor_worn``, ``nether.bastion_type``). A few
phase deadlines need state that only a skill or tracker can produce; those keys are
defined here, each with a payload model. A missing or malformed payload is UNKNOWN and
the predicate fails closed (see each predicate's ``on_unknown``).

    key                          payload                producer     read by
    nether.search_progress       NetherSearch           M14 search   supervisor.inner_quadrants_exhausted
    nether.bastion_gold          BastionGold            M14 booth    supervisor.gold_gone_short_of_target
    endgame.dig                  DigState               M15 dig      supervisor.bedrock_without_stone_bricks
    endgame.portal_frames        PortalFrames           M15          supervisor.frames_filled_but_one, INV-B
    endgame.stronghold_search    StrongholdSearch       M15 DFS      supervisor.dfs_depth_exceeds
    endgame.arrival              EndArrival             M15          supervisor.platform_gap / platform_buried
    survival.enclosure           gates Enclosure (+ optional interior_width_blocks)   INV-F, dusk
    worldmodel.armor_worn        gates ArmorWorn        M06          nether exit gate (worn boots)
    worldmodel.death_point       dict (M06 contract)    M06          deaths (corpse-run window)

Chest contents on BANK_CHEST / SPARE_KIT_CHEST coordinate entries follow the M06
convention: ``attrs["contents"]`` maps compact labels (``ender_pearl``,
``potion[fire_resistance]``) to counts; banking skills set ``sealed``, ``near_respawn`` and
``respawn_entry_id`` (the gates' bank contract) and a destroyed chest is flagged
``destroyed: True`` (or retired with a reason containing "destroyed").
"""

import re
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rsg.core.items import ItemId
from rsg.gates.signals import Enclosure, coerce_payload

__all__ = [
    "BANK_KINDS_ATTR_CONTENTS",
    "EXTRA_BASTION_GOLD",
    "EXTRA_DEATH_POINT",
    "EXTRA_DIG",
    "EXTRA_END_ARRIVAL",
    "EXTRA_NETHER_SEARCH",
    "EXTRA_PORTAL_FRAMES",
    "EXTRA_STRONGHOLD_SEARCH",
    "SUPERVISOR_PAYLOADS",
    "BastionGold",
    "DigState",
    "EndArrival",
    "NetherSearch",
    "PortalFrames",
    "StrongholdSearch",
    "enclosure_geometry",
    "parse_item_label",
    "parse_contents",
]

EXTRA_NETHER_SEARCH: Final = "nether.search_progress"
EXTRA_BASTION_GOLD: Final = "nether.bastion_gold"
EXTRA_DIG: Final = "endgame.dig"
EXTRA_PORTAL_FRAMES: Final = "endgame.portal_frames"
EXTRA_STRONGHOLD_SEARCH: Final = "endgame.stronghold_search"
EXTRA_END_ARRIVAL: Final = "endgame.arrival"
EXTRA_DEATH_POINT: Final = "worldmodel.death_point"

BANK_KINDS_ATTR_CONTENTS: Final = "contents"


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class NetherSearch(_Payload):
    """``nether.search_progress``: the quadrant search around the Nether-side portal."""

    exhausted: bool  # every inner quadrant has been searched without a structure bearing
    quadrants_searched: int | None = Field(default=None, ge=0)


class BastionGold(_Payload):
    """``nether.bastion_gold``: whether the target bastion still has reachable gold."""

    exhausted: bool
    ingots_remaining_est: int | None = Field(default=None, ge=0)


class DigState(_Payload):
    """``endgame.dig``: the dig-down toward a stronghold estimate."""

    bedrock_reached: bool
    stone_bricks_seen: bool


class PortalFrames(_Payload):
    """``endgame.portal_frames``: the End portal frame ring as seen in the portal room."""

    visible: bool
    filled: int | None = Field(default=None, ge=0)
    total: int | None = Field(default=None, ge=1)


class StrongholdSearch(_Payload):
    """``endgame.stronghold_search``: the room-graph search state."""

    depth_rooms: int = Field(ge=0)  # rooms below the last five-way on the current branch


class EndArrival(_Payload):
    """``endgame.arrival``: the obsidian platform's situation on End entry."""

    kind: Literal["open", "gap", "overhang", "buried"]


SUPERVISOR_PAYLOADS: Final[dict[str, type[BaseModel]]] = {
    EXTRA_NETHER_SEARCH: NetherSearch,
    EXTRA_BASTION_GOLD: BastionGold,
    EXTRA_DIG: DigState,
    EXTRA_PORTAL_FRAMES: PortalFrames,
    EXTRA_STRONGHOLD_SEARCH: StrongholdSearch,
    EXTRA_END_ARRIVAL: EndArrival,
}


_LABEL_RE = re.compile(r"^(?P<item>[a-z0-9_:./-]+)(\[(?P<variant>[a-z0-9_]+)\])?$")


def parse_item_label(label: str) -> tuple[ItemId, str | None] | None:
    """``ender_pearl`` -> ("minecraft:ender_pearl", None); ``potion[fire_resistance]`` -> (potion, variant)."""
    m = _LABEL_RE.match(label.strip().lower())
    if m is None:
        return None
    item = m.group("item")
    if ":" not in item:
        item = f"minecraft:{item}"
    return item, m.group("variant")


def parse_contents(raw: Any) -> dict[tuple[ItemId, str | None], int] | None:
    """Chest contents from coordinate-entry attrs (M06 label map); ``None`` when absent or malformed."""
    if not isinstance(raw, dict):
        return None
    out: dict[tuple[ItemId, str | None], int] = {}
    for label, n in raw.items():
        if not isinstance(label, str) or isinstance(n, bool) or not isinstance(n, int):
            return None
        key = parse_item_label(label)
        if key is None:
            return None
        if n > 0:
            out[key] = out.get(key, 0) + n
    return out


def enclosure_geometry(value: Any) -> tuple[Enclosure | None, float | None]:
    """The gates' ``Enclosure`` payload plus an optional ``interior_width_blocks``.

    The gates model has no interior width (needed by INV-F's "3x3 interior" branch), so a
    producer may add ``interior_width_blocks`` to a dict payload; it is read here and the rest
    is validated as the gates model. See the cross-module request in docs/modules/supervisor.md.
    """
    width: float | None = None
    if isinstance(value, dict):
        raw = dict(value)
        w = raw.pop("interior_width_blocks", None)
        if isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0:
            width = float(w)
        try:
            return Enclosure.model_validate(raw), width
        except ValidationError:
            return None, None
    enc = coerce_payload(value, Enclosure)
    if enc is not None:
        w = getattr(value, "interior_width_blocks", None)
        if isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0:
            width = float(w)
    return enc, width
