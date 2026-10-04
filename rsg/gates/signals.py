"""The observation vocabulary the gate predicates read (a contract for producers).

Gate predicates read only the frozen :class:`~rsg.core.worldview.WorldView`. Most of
what they need is already a core field (dimension, detections, hazards, HUD, inventory
ledger, coordinate book, milestones). The rest is situational geometry that a skill or
the world model establishes (an obsidian block verified between the player and the
pillow, a 2-high roofed cell, the blaze bunker, ...). Those arrive as
``WorldView.extras`` readings under the namespaced keys defined here, with the payload
models defined here.

Producers (the world model fusing skill proposals and perception) put a payload model
instance, or a plain ``dict`` that validates against it, into a ``Reading`` under the
key. When a key is absent, UNKNOWN or UNAVAILABLE the gate that needs it fails closed:
the hazardous options stay removed and exceptions do not apply. Nothing here is ever
assumed; an ASSUMED-provenance reading never verifies anything. A payload that does not
validate (including any malformed element of a tuple payload) counts as unknown.

Producer per key, and the provenances that VERIFY a positive safety condition read from
it (besides the observational provenances of the run mode, ``evidence_allowed``; see
:data:`DERIVED_EVIDENCE_BY_KEY`). ASSUMED and DEAD_RECKONED never verify anything:

    key                       producer                                         derived provenances accepted
    endgame.dragon            M15 dragon tracker (boss bar + detector, owns     CALCULATED
                              the perched / flying decision)
    endgame.crystals_alive    M15 crystal tracker (count of standing crystals)  CALCULATED, LEDGER
    endgame.bed_cover         M15 perch-bed set-up (F3 targeted-block read)     none (pixels only)
    endgame.pillar_climb      M15 caged-crystal climb (water at the base)       LEDGER
    endgame.aim_target        M15 aiming skills (crosshair on crystal / head)   none (pixels only)
    survival.enclosure        M12 shelters / cells (walls, roof, height)        LEDGER, CALCULATED
    survival.pillar           M12/M13 pillar stand (height, built pre-fight)    LEDGER, CALCULATED
    survival.boat_drop_plan   M12/M13 boat descent (planned drop, blocks)       CALCULATED
    nether.blaze_bunker       M14 spawner bunker (doorway geometry, distance)   LEDGER, CALCULATED
    nether.bastion_type       M14 bastion classifier (from outside)             read at danger/confident level only
    portal.frame_cell         M13 portal casting (water around the cell)        LEDGER
    worldmodel.armor_worn     M06 world model (armour slots from the inventory  LEDGER (committed from PIXEL_GUI
                              screen; kept as a ledger entry once it closes)    while the screen was open)
    worldmodel.mob_tracks     M06 world model (recently seen, now out of view)  read at danger/confident level only

Dragon detections: the dragon tracker (M15) owns the perched / flying decision and
publishes it as ``endgame.dragon``. A dragon detection (``entity.minecraft.ender_dragon``
or any ``hitbox.dragon.*`` class) MAY carry the tag ``perched`` or ``flying``; an
untagged detection means "mode unknown" and never vetoes a verified PERCHED state.
A ``flying`` tag always vetoes.

Milestones: the supervisor records ``end.arrived`` on EVERY End entry (including a
re-entry after a death); ``gates.end_arrival_complete`` uses the latest ``end.arrived``
versus the latest ``end.inside_ring`` record to tell an arrival episode apart.
"""

from enum import StrEnum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.items import ItemId
from rsg.core.observation import Detection
from rsg.core.provenance import Provenance

# --- extras keys ------------------------------------------------------------------------------------------

EXTRA_DRAGON: Final = "endgame.dragon"
EXTRA_CRYSTALS_ALIVE: Final = "endgame.crystals_alive"
EXTRA_BED_COVER: Final = "endgame.bed_cover"
EXTRA_PILLAR_CLIMB: Final = "endgame.pillar_climb"
EXTRA_AIM_TARGET: Final = "endgame.aim_target"
EXTRA_ENCLOSURE: Final = "survival.enclosure"
EXTRA_PILLAR: Final = "survival.pillar"
EXTRA_BOAT_DROP_PLAN: Final = "survival.boat_drop_plan"
EXTRA_BLAZE_BUNKER: Final = "nether.blaze_bunker"
EXTRA_BASTION_TYPE: Final = "nether.bastion_type"
EXTRA_FRAME_CELL: Final = "portal.frame_cell"
EXTRA_ARMOR_WORN: Final = "worldmodel.armor_worn"
EXTRA_MOB_TRACKS: Final = "worldmodel.mob_tracks"

# --- milestone ids (from rsg/core/data/phases.yaml; tests assert they exist there) --------------------------

MS_GOLD_BOOTS_ON: Final = "nether.gold_boots_on"
MS_END_ARRIVED: Final = "end.arrived"
MS_END_INSIDE_RING: Final = "end.inside_ring"
MS_CRYSTALS_CLEARED: Final = "dragon.crystals_cleared"
MS_FIRST_PERCH: Final = "dragon.first_perch"
MS_DRAGON_KILLED: Final = "dragon.killed"

DRAGON_PHASE: Final = "dragon"  # rsg.core.knowledge.PhaseId.DRAGON value

# --- detection classes (rsg.core.observation.Detection.cls prefixes) ------------------------------------

CLS_PIGLIN: Final = "entity.minecraft.piglin"  # also matches a (1.16.2+) piglin_brute: conservative
CLS_ZOMBIFIED_PIGLIN: Final = "entity.minecraft.zombified_piglin"
CLS_ENDERMAN: Final = "entity.minecraft.enderman"
CLS_WITHER_SKELETON: Final = "entity.minecraft.wither_skeleton"
CLS_END_CRYSTAL: Final = "entity.minecraft.end_crystal"
CLS_DRAGON: Final = ("entity.minecraft.ender_dragon", "hitbox.dragon")
TAG_PERCHED: Final = "perched"
TAG_FLYING: Final = "flying"
CLS_HAZARD_LAVA: Final = "hazard.lava"  # rsg.training.label_projection maps minecraft:lava here

# --- item and effect ids -------------------------------------------------------------------------------------

FIRE_RESISTANCE_EFFECT: Final = "minecraft:fire_resistance"
FIRE_RESISTANCE_ITEMS: Final[tuple[tuple[ItemId, str], ...]] = (
    ("minecraft:potion", "fire_resistance"),
    ("minecraft:potion", "long_fire_resistance"),
    ("minecraft:splash_potion", "fire_resistance"),
    ("minecraft:splash_potion", "long_fire_resistance"),
)

STABLES: Final = "stables"  # bastion type label (fact bastion.types)

# --- the gate tag vocabulary (docs/MODULES.md "Gate tag vocabulary") ----------------------------------

GATE_TAG_VOCABULARY: Final[frozenset[str]] = frozenset(
    {
        "uses_bed",
        "melee_crystal",
        "attack_dragon",
        "hide",
        "enter_fountain",
        "shelter",
        "jump_near_dragon",
        "jump_attack",
        "stand_on_pillar",
        "climb_pillar",
        "pearl_throw",
        "leave_pillar_ring",
        "look_horizon_move",
        "look_at_enderman",
        "wear_pumpkin",
        "sword",
        "deflect_fireball",
        "approach_piglins",
        "barter",
        "enter_bastion",
        "loot_bastion",
        "enter_treasure_room",
        "open_chest",
        "break_chest",
        "break_gold_block",
        "mine_nether_gold",
        "attack_piglin",
        "melee_wither_skeleton",
        "fight_blaze_open",
        "attack_golem",
        "melee",
        "combat",
        "dig_down_1x1",
        "break_block_underfoot",
        "break_block_overhead",
        "unsneaked_move_near_edge",
        "sprint",
        "lava_adjacent",
        "cross_open_lava_unwalled",
        "tunnel_1x2_plain",
        "boat_drop",
        "place_flammable_near_lava",
        "place_lava_frame_cell",
        "shelter_1x1",
        "store_irreplaceables",
    }
)
"""Every tag a skill may declare in ``SkillSpec.gate_tags`` for the gate catalog."""

COMBAT_TAGS: Final[frozenset[str]] = frozenset(
    {
        "melee",
        "combat",
        "attack_dragon",
        "attack_golem",
        "attack_piglin",
        "melee_crystal",
        "melee_wither_skeleton",
        "fight_blaze_open",
        "jump_attack",
        "deflect_fireball",
    }
)
"""Tags that mean a fight; the option scorer applies the risk policy's pre-fight rules to them."""


# --- payload models -------------------------------------------------------------------------------------------


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DragonMode(StrEnum):
    PERCHED = "perched"  # sitting on the fountain (head stationary)
    FLYING = "flying"
    DYING = "dying"  # death animation running
    DEAD = "dead"


class DragonState(_Payload):
    """``endgame.dragon``: what the dragon tracker currently believes."""

    mode: DragonMode
    distance_blocks: float | None = Field(default=None, ge=0.0)
    perches_completed: int | None = Field(default=None, ge=0)  # perches that have ENDED (take-off seen)


class BedCover(_Payload):
    """``endgame.bed_cover``: the block between the player and the bed pillow, as read."""

    block_id: ItemId  # e.g. read off the F3 targeted-block line
    between_player_and_pillow: bool


class PillarClimb(_Payload):
    """``endgame.pillar_climb``: the caged-pillar climb set-up."""

    water_at_base: bool


class AimTarget(StrEnum):
    NONE = "none"
    END_CRYSTAL = "end_crystal"
    DRAGON_HEAD = "dragon_head"


class Enclosure(_Payload):
    """``survival.enclosure``: the shelter or cell the player is standing in."""

    walled_in: bool  # no line of sight in or out at body height
    roofed: bool
    interior_height_blocks: float | None = Field(default=None, gt=0.0)
    wall_thickness_blocks: int | None = Field(default=None, ge=0)


class PillarStand(_Payload):
    """``survival.pillar``: the pillar the player stands on (golem / mob fights)."""

    standing_on_top: bool
    height_blocks: float = Field(ge=0.0)
    built_before_engagement: bool


class BlazeBunker(_Payload):
    """``nether.blaze_bunker``: the spawner bunker geometry the player is in.

    ``spawner_distance_blocks`` is the horizontal distance in blocks from the doorway
    opening to the spawner block (catalog: "1-2 blocks from the spawner"); unknown
    (``None``) never verifies the bunker.
    """

    in_bunker: bool
    doorway_width_blocks: int | None = Field(default=None, ge=0)
    doorway_height_blocks: float | None = Field(default=None, ge=0.0)
    spawner_distance_blocks: float | None = Field(default=None, ge=0.0)


class FrameCell(_Payload):
    """``portal.frame_cell``: water state around the lava target cell of the portal frame."""

    water_in_or_beside: bool
    water_only_below: bool


class ArmorWorn(_Payload):
    """``worldmodel.armor_worn``: item ids in the armour slots, as read from the inventory screen."""

    items: tuple[ItemId, ...] = ()
    complete: bool = True  # all four armour slots were read


PAYLOAD_MODELS: Final[dict[str, type[BaseModel] | type[StrEnum] | type]] = {
    EXTRA_DRAGON: DragonState,
    EXTRA_CRYSTALS_ALIVE: int,
    EXTRA_BED_COVER: BedCover,
    EXTRA_PILLAR_CLIMB: PillarClimb,
    EXTRA_AIM_TARGET: AimTarget,
    EXTRA_ENCLOSURE: Enclosure,
    EXTRA_PILLAR: PillarStand,
    EXTRA_BOAT_DROP_PLAN: float,
    EXTRA_BLAZE_BUNKER: BlazeBunker,
    EXTRA_BASTION_TYPE: str,
    EXTRA_FRAME_CELL: FrameCell,
    EXTRA_ARMOR_WORN: ArmorWorn,
    EXTRA_MOB_TRACKS: tuple,  # tuple[rsg.core.observation.Detection, ...]
}
"""Payload type expected under each extras key (for producers and the coverage tests)."""

DERIVED_EVIDENCE_BY_KEY: Final[dict[str, frozenset[Provenance]]] = {
    EXTRA_DRAGON: frozenset({Provenance.CALCULATED}),
    EXTRA_CRYSTALS_ALIVE: frozenset({Provenance.CALCULATED, Provenance.LEDGER}),
    EXTRA_BED_COVER: frozenset(),
    EXTRA_PILLAR_CLIMB: frozenset({Provenance.LEDGER}),
    EXTRA_AIM_TARGET: frozenset(),
    EXTRA_ENCLOSURE: frozenset({Provenance.LEDGER, Provenance.CALCULATED}),
    EXTRA_PILLAR: frozenset({Provenance.LEDGER, Provenance.CALCULATED}),
    EXTRA_BOAT_DROP_PLAN: frozenset({Provenance.CALCULATED}),
    EXTRA_BLAZE_BUNKER: frozenset({Provenance.LEDGER, Provenance.CALCULATED}),
    EXTRA_BASTION_TYPE: frozenset(),
    EXTRA_FRAME_CELL: frozenset({Provenance.LEDGER}),
    EXTRA_ARMOR_WORN: frozenset({Provenance.LEDGER}),
    EXTRA_MOB_TRACKS: frozenset(),
}
"""Derived provenances that VERIFY a positive condition read from each extras key, in addition
to the run mode's observational provenances. Fused geometry, tracker counts and ledger
entries committed from pixel evidence are honestly derived, so they are accepted where the
key is inherently derived. ASSUMED (a prediction) and DEAD_RECKONED (integrated drift) are
never listed. Keys read only at danger / confident level map to the empty set."""


def coerce_payload(value: Any, model: Any) -> Any | None:
    """Return ``value`` as ``model`` (instance, dict or enum value), or ``None`` if it does not fit.

    A payload that does not validate is treated as unknown (the gate fails closed); it is
    never repaired or guessed.
    """
    if value is None:
        return None
    try:
        if isinstance(model, type) and issubclass(model, BaseModel):
            if isinstance(value, model):
                return value
            if isinstance(value, dict):
                return model.model_validate(value)
            return None
        if isinstance(model, type) and issubclass(model, StrEnum):
            return model(value)
        if model is int:
            return value if isinstance(value, int) and not isinstance(value, bool) else None
        if model is float:
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        if model is str:
            return value if isinstance(value, str) else None
        if model is tuple:
            return tuple(value) if isinstance(value, (tuple, list)) else None
        if model is Detection:
            if isinstance(value, Detection):
                return value
            return Detection.model_validate(value) if isinstance(value, dict) else None
    except (ValueError, TypeError):
        return None
    return None
