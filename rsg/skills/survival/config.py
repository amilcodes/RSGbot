"""Tuning for the survival skills (control and planning parameters, not game facts).

Game numbers (despawn time, sleep window, refusal box, regeneration threshold, movement
speeds ...) come from the run's :class:`~rsg.core.knowledge.FactBase` through
:class:`~rsg.skills.survival.facts.SurvivalFacts`. What lives here are the agent's own
choices: which blocks to build with, how far "beside the respawn point" is, how long to
hold cover, how many search rounds a corpse run makes. Override per run by putting a
:class:`SurvivalConfig` in ``SkillContext.extras["survival_config"]``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

CONFIG_EXTRA_KEY = "survival_config"
LANG_EXTRA_KEY = "lang"
"""``SkillContext.extras`` key of the client language table (``AssetSource.lang()``), used to
resolve chat lines by text when perception did not tag them with a lang key."""


class SurvivalConfig(BaseModel):
    """Planning and control parameters of the survival skills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # -- materials -------------------------------------------------------------------------
    building_blocks: tuple[str, ...] = (
        "minecraft:cobblestone",
        "minecraft:stone",
        "minecraft:blackstone",
        "minecraft:netherrack",
        "minecraft:end_stone",
        "minecraft:dirt",
        "minecraft:andesite",
        "minecraft:diorite",
        "minecraft:granite",
    )
    """Placeable shelter blocks, best first (cobblestone resists ghast blasts; dirt is a last resort).
    Only blocks that exist in 1.16.1."""
    ghast_proof_blocks: tuple[str, ...] = (
        "minecraft:cobblestone",
        "minecraft:stone",
        "minecraft:blackstone",
        "minecraft:andesite",
        "minecraft:diorite",
        "minecraft:granite",
        "minecraft:end_stone",
    )
    """Fallback for :meth:`SurvivalFacts.ghast_proof` when the fact base carries no ``block.<name>``
    blast resistance: blocks known to reach ``ghast.min_unbreakable_blast_resistance``. In the
    Nether, shelters use these first and report whether every placed block was one of them."""
    bank_shell_blocks: tuple[str, ...] = ("minecraft:cobblestone", "minecraft:stone", "minecraft:blackstone")
    """Blocks for a bank-chest shell (the playbook asks for a cobblestone shell)."""
    pickaxes: tuple[str, ...] = ("minecraft:diamond_pickaxe", "minecraft:iron_pickaxe", "minecraft:stone_pickaxe", "minecraft:golden_pickaxe", "minecraft:wooden_pickaxe")
    """Best first: digging uses the first held; the spare kit gets the last held when two are carried."""
    non_solid_block_patterns: tuple[str, ...] = (
        "minecraft:grass",
        "minecraft:tall_grass",
        "minecraft:fern",
        "minecraft:large_fern",
        "minecraft:dead_bush",
        "minecraft:snow",
        "minecraft:fire",
        "minecraft:soul_fire",
        "*_flower",
        "*_tulip",
        "minecraft:dandelion",
        "minecraft:poppy",
        "minecraft:blue_orchid",
        "minecraft:allium",
        "minecraft:azure_bluet",
        "minecraft:oxeye_daisy",
        "minecraft:cornflower",
        "minecraft:lily_of_the_valley",
        "*_sapling",
        "*_mushroom",
        "*torch",
        "*_carpet",
        "*vine*",
        "*_roots",
        "minecraft:nether_sprouts",
        "*_fungus",
        "minecraft:sugar_cane",
        "minecraft:sweet_berry_bush",
        "*_button",
        "*_pressure_plate",
        "*sign",
        "*rail",
        "minecraft:cobweb",
        "minecraft:ladder",
        "minecraft:lever",
        "minecraft:redstone_wire",
        "minecraft:tripwire",
        "minecraft:nether_portal",
        "*_leaves",
    )
    """Blocks the F3 targeted-block line shows that do NOT seal a cell (plants, snow layers,
    torches ...; leaves too: they let light through and decay once their tree is cut). A shelter
    cell holding one is cleared and filled."""

    # -- eating ----------------------------------------------------------------------------
    eat_abort_hostile_blocks: float = Field(3.0, gt=0.0)
    """``survival.eat`` abort radius (docs/MODULES.md: hostile within 3 blocks)."""
    eat_retreat_ticks: int = Field(40, ge=1)

    # -- shelters --------------------------------------------------------------------------
    shelter_interior_half_width: int = Field(1, ge=1, le=2)
    """Half width of the box interior: 1 gives the 3x3 interior INV-F asks for."""
    shelter_interior_height: int = Field(2, ge=2, le=3)
    shelter_remove_pillar: bool = False
    """Break the one-block pillar used to roof a surface shelter (frees the centre cell)."""
    shelter_scan_max_blocks: float = Field(3.5, gt=0.0)
    """A verification ray that hits nothing within this distance marks a possible opening."""
    enclosure_max_age_ticks: int = Field(2400, ge=1)
    """The ``survival.enclosure`` signal expires this long after the last verification."""
    infer_range_blocks: float = Field(6.0, ge=0.0, le=20.0)
    """A look also tells that the cells its ray crossed before the targeted block are free (this far)."""
    max_placement_attempts: int = Field(4, ge=1)
    max_stand_moves: int = Field(4, ge=0)

    # -- line of sight ---------------------------------------------------------------------
    cover_hold_s: float = Field(1.0, ge=1.0)
    """Seconds to stay behind cover (docs/MODULES.md: at least 1 s)."""
    cover_step_blocks: tuple[float, ...] = (1.0, 2.0)
    cover_headings_deg: tuple[float, ...] = (180.0, 135.0, -135.0, 90.0, -90.0)
    """Offsets from the shooter's bearing tried when stepping behind cover."""

    # -- threats ---------------------------------------------------------------------------
    evade_distance_blocks: float = Field(20.0, gt=0.0)
    """Retreat until a melee threat is this far (beyond the 16-block follow range of hostile mobs)."""
    evade_min_blocks: float = Field(14.0, gt=0.0)
    """While watching, retreat again when the threat is seen closer than this."""
    evade_rounds: int = Field(6, ge=1)
    evade_leg_blocks: float = Field(4.0, gt=0.0)
    evade_leg_ticks: int = Field(30, ge=1)
    evade_probe_ticks: int = Field(12, ge=1)
    """Each flee heading is first walked this long: under half a block of movement marks it blocked
    (a wall or a step out of water) without spending the whole leg (and three jumps) on it."""
    evade_check_ticks: int = Field(40, ge=1)
    evade_alert_ticks: int = Field(4, ge=1)
    """While watching, the subtitles are read this often: a creeper's hiss leaves 1.5 s to get
    7 blocks away, and one that walks up unseen (terrain between) gives no other warning."""
    evade_unseen_fuse_multiple: float = Field(2.0, gt=0.0)
    """Retreat from a creeper only heard (hiss, no detection) for this many fuse times (fact
    ``creeper.fuse``)."""

    # -- beds and respawn ------------------------------------------------------------------
    base_max_blocks: float = Field(8.0, gt=0.0)
    """Bed and chests are placed within this distance of the base anchor (phases.yaml uses 8)."""
    bed_click_wait_ticks: int = Field(10, ge=1)
    sleep_extra_wait_ticks: int = Field(40, ge=0)
    max_bed_sites: int = Field(6, ge=1)
    bed_approach_blocks: float = Field(1.3, gt=0.0)
    """Stand this close to the foot of the base bed before clicking it (the reach is measured
    from the head block, one cell further)."""
    pick_up_bed_after_sleep: bool = False
    """Break a bed placed by ``sleep_or_seal_in`` after use. Applies only when no
    'Respawn point set' message was read and no confirmed respawn point existed: a bed the
    message confirmed IS the respawn point and is never taken back."""
    open_after_sleep: bool = True
    """After sleeping inside a shelter (morning), open its doorway."""
    bed_attempt_ticks_estimate: int = Field(100, ge=0)
    seal_ticks_estimate: int = Field(330, ge=0)
    """Planning estimates for the dusk choice: try the bed in the open only if, when refused, the
    shelter can still be finished before the first outdoor spawns; otherwise seal in first and
    sleep inside it."""

    # -- chests ----------------------------------------------------------------------------
    chest_min_distance_from_bed: float = Field(2.0, ge=1.0)
    near_respawn_blocks: float = Field(8.0, gt=0.0)
    """A bank chest within this distance of the active bed (same dimension) is 'beside' it."""
    nether_bank_portal_blocks: float = Field(16.0, gt=0.0)
    """In the Nether, a bank chest within this distance of the Nether portal linked to the
    respawn base counts as beside the respawn point (the INV-C bank at the Nether portal)."""
    spare_kit_food_items: int = Field(4, ge=0)
    spare_kit_blocks: int = Field(16, ge=0)
    spare_kit_keep_blocks: int = Field(16, ge=0)
    spare_kit_keep_food_items: int = Field(4, ge=0)
    keep_fire_resistance: int = Field(1, ge=0)
    """Fire-resistance potions kept when banking objectives before the fortress (playbook: one)."""

    # -- corpse runs and travel ------------------------------------------------------------
    travel_detour_factor: float = Field(1.4, ge=1.0)
    """Path length / straight-line distance assumed when estimating a walk."""
    portal_transit_ticks: int = Field(100, ge=1)
    """Planning estimate for standing in a Nether portal until the transfer (game: about 4 s)."""
    pickup_ticks: int = Field(400, ge=0)
    """Planning estimate for collecting the scattered items at the death point."""
    corpse_recheck_ticks: int = Field(200, ge=1)
    collect_radius_blocks: float = Field(8.0, gt=0.0)
    collect_rounds: int = Field(12, ge=1)
    collect_sweep_pitches: tuple[float, ...] = (35.0, 65.0)
    collect_sweep_step_deg: float = Field(45.0, gt=0.0)
    collect_grid_radius_blocks: float = Field(2.0, ge=0.0)
    collect_grid_step_blocks: float = Field(1.0, ge=0.0)
    """When a sweep sees nothing, walk this grid over the spot once (pits hide items); 0 disables."""
    walk_segment_blocks: float = Field(24.0, gt=0.0)
    detour_blocks: float = Field(6.0, gt=0.0)
    max_detours: int = Field(4, ge=0)
    respawn_wait_ticks: int = Field(60, ge=1)
    restock_radius_blocks: float = Field(48.0, gt=0.0)

    @classmethod
    def from_extras(cls, extras: dict[str, Any]) -> "SurvivalConfig":
        """The config in ``extras["survival_config"]`` (a model or a dict), else the defaults."""
        raw = extras.get(CONFIG_EXTRA_KEY)
        if isinstance(raw, SurvivalConfig):
            return raw
        if isinstance(raw, dict):
            return cls.model_validate(raw)
        return cls()
