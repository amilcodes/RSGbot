"""Tuning for the Overworld and portal skills (control and planning parameters, not game facts).

Game numbers (iron height, golem pillar height, treasure offset, smelting time, water flow,
cast time box ...) come from :class:`~rsg.skills.overworld.facts.FieldFacts`. What lives here
are the agent's own choices: which blocks scaffold a frame, how far to look, how many swings
to try, which loot is worth a slot. Override per run with a model or dict in
``SkillContext.extras["overworld_config"]`` / ``extras["portal_config"]``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

OVERWORLD_CONFIG_KEY = "overworld_config"
PORTAL_CONFIG_KEY = "portal_config"

NON_FLAMMABLE_SCAFFOLD: tuple[str, ...] = (
    "minecraft:cobblestone",
    "minecraft:dirt",
    "minecraft:stone",
    "minecraft:andesite",
    "minecraft:diorite",
    "minecraft:granite",
    "minecraft:netherrack",
    "minecraft:sandstone",
    "minecraft:blackstone",
)
"""Blocks a frame is scaffolded with (``gate.portal.scaffold_not_wood``: never planks, logs or leaves)."""


class OverworldConfig(BaseModel):
    """Planning and control parameters of the ``overworld.*`` skills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # -- spawn survey ---------------------------------------------------------------------------------------------
    survey_step_deg: float = Field(45.0, gt=5.0, le=90.0)
    """Yaw step of the survey sweep (the detector's horizontal field covers more than this)."""
    survey_pitches: tuple[float, ...] = (0.0, 12.0)
    """Pitches of the sweep: the horizon, then slightly down (lava pools and wrecks lie low)."""
    survey_pillar_blocks: int = Field(3, ge=0, le=3)
    """When the first sweep sees nothing, pillar up this many blocks ("the nearest high ground")
    and sweep again; never above the voluntary-drop limit (the player steps off afterwards)."""
    survey_min_confidence: float = Field(0.5, ge=0.0, le=1.0)
    """Detections below this confidence are recorded as hints only (not as structures)."""
    survey_max_blind_share: float = Field(0.25, ge=0.0, lt=1.0)
    """Largest share of survey captures with the detection channel unreadable for which the
    survey still reports its ranking; above it the survey fails closed
    (``overworld.perception_unknown``) after recording what it did see."""

    # -- tools -------------------------------------------------------------------------------------------------------
    tools_by_kind: dict[str, tuple[str, ...]] = Field(
        default_factory=lambda: {
            "pickaxe": ("minecraft:diamond_pickaxe", "minecraft:iron_pickaxe", "minecraft:stone_pickaxe", "minecraft:golden_pickaxe", "minecraft:wooden_pickaxe"),
            "axe": ("minecraft:diamond_axe", "minecraft:iron_axe", "minecraft:stone_axe", "minecraft:golden_axe", "minecraft:wooden_axe"),
            "shovel": ("minecraft:diamond_shovel", "minecraft:iron_shovel", "minecraft:stone_shovel", "minecraft:golden_shovel", "minecraft:wooden_shovel"),
            "hoe": ("minecraft:diamond_hoe", "minecraft:iron_hoe", "minecraft:stone_hoe", "minecraft:golden_hoe", "minecraft:wooden_hoe"),
        }
    )
    """Tool items per kind, best first (the block-to-kind table is fact block.preferred_tool)."""
    weapons: tuple[str, ...] = ("minecraft:iron_axe", "minecraft:stone_axe", "minecraft:diamond_axe", "minecraft:golden_axe", "minecraft:wooden_axe")
    """Melee weapons, best first: axes only (gate.weapon.no_sword)."""

    # -- structures and loot ------------------------------------------------------------------------------------
    approach_tolerance_blocks: float = Field(3.0, gt=0.0)
    chest_search_radius_blocks: float = Field(24.0, gt=0.0)
    max_chests_per_structure: int = Field(6, ge=1)
    wanted_loot: tuple[str, ...] = (
        "minecraft:iron_ingot",
        "minecraft:iron_nugget",
        "minecraft:iron_block",
        "minecraft:gold_ingot",
        "minecraft:gold_nugget",
        "minecraft:gold_block",
        "minecraft:diamond",
        "minecraft:obsidian",
        "minecraft:flint_and_steel",
        "minecraft:fire_charge",
        "minecraft:flint",
        "minecraft:bread",
        "minecraft:wheat",
        "minecraft:cooked_cod",
        "minecraft:cooked_salmon",
        "minecraft:carrot",
        "minecraft:potato",
        "minecraft:baked_potato",
        "minecraft:apple",
        "minecraft:golden_apple",
        "minecraft:enchanted_golden_apple",
        "minecraft:golden_carrot",
        "minecraft:iron_pickaxe",
        "minecraft:iron_axe",
        "minecraft:iron_shovel",
        "minecraft:iron_helmet",
        "minecraft:iron_chestplate",
        "minecraft:iron_leggings",
        "minecraft:iron_boots",
        "minecraft:golden_helmet",
        "minecraft:golden_chestplate",
        "minecraft:golden_leggings",
        "minecraft:golden_boots",
        "minecraft:*_bed",
        "minecraft:white_wool",
        "minecraft:string",
        "minecraft:bucket",
        "minecraft:water_bucket",
        "minecraft:filled_map",
        "minecraft:shield",
        "minecraft:crossbow",
        "minecraft:arrow",
        "minecraft:oak_log",
        "minecraft:spruce_log",
        "minecraft:dark_oak_log",
        "minecraft:tnt",
        "minecraft:emerald",
    )
    """Loot taken from structure chests (everything else stays: the inventory is not unlimited).
    Entries with ``*`` are patterns (``minecraft:*_bed``: a bed of any colour)."""
    blacksmith_markers: tuple[str, ...] = ("minecraft:grindstone",)
    """Blocks that mark the village blacksmith (the iron chest): chests within
    ``blacksmith_marker_blocks`` of one are opened first."""
    blacksmith_marker_blocks: float = Field(4.0, gt=0.0)
    max_beds: int = Field(3, ge=0, le=9)
    """Beds taken from a village (the dragon fight never needs one: crystals are shot first)."""
    max_hay_bales: int = Field(7, ge=0, le=20)

    # -- golem ---------------------------------------------------------------------------------------------------
    golem_stand_blocks: float = Field(2.0, gt=0.5, le=6.0)
    """Horizontal distance from the idle golem at which the pillar goes up."""
    golem_swing_budget: int = Field(30, ge=1)
    golem_no_hit_swings: int = Field(6, ge=1)
    """This many full-cooldown swings without a sign of a hit means the golem is out of reach."""
    golem_wait_ticks: int = Field(200, ge=1)
    """Ticks to wait on the pillar for the angry golem to come to its base."""
    golem_hurt_subtitles: tuple[str, ...] = ("subtitles.entity.iron_golem.hurt", "subtitles.entity.iron_golem.damage")
    golem_death_subtitles: tuple[str, ...] = ("subtitles.entity.iron_golem.death",)
    """Subtitle keys that prove the golem died (positive evidence for leaving the pillar)."""
    golem_drop_classes: tuple[str, ...] = ("item.minecraft.iron_ingot", "item.minecraft.poppy")
    """Item detections that prove the golem died where it stood (its drops)."""
    golem_death_empty_sweeps: int = Field(3, ge=2)
    """Readable looks in a row without the golem that, together with landed hits adding up to its
    health, count as its death when neither a subtitle nor its drops show."""
    golem_collect_radius_blocks: float = Field(6.0, gt=0.0)

    # -- buried treasure ----------------------------------------------------------------------------------------
    treasure_map_switch_blocks: float = Field(6.0, gt=0.0)
    """Within this distance of the map's X the walk switches to the F3 Chunk line."""
    treasure_walk_leg_blocks: float = Field(24.0, gt=0.0)
    treasure_max_legs: int = Field(30, ge=1)
    treasure_max_depth_blocks: int = Field(8, ge=1, le=24)
    """Deepest the dig goes below the surface before giving up on a treasure cell."""

    # -- descending and mining ---------------------------------------------------------------------------------
    staircase_heading: str | None = None
    """Heading of the descent (None: the current facing's cardinal)."""
    strip_mine_blocks: int = Field(24, ge=0, le=96)
    """Length of the 2-wide trench driven at the target depth when no ore is in view."""
    ore_scan_step_deg: float = Field(45.0, gt=5.0, le=180.0)
    ore_scan_pitches: tuple[float, ...] = (0.0, 35.0, -25.0)
    ore_reach_margin_blocks: float = Field(0.2, ge=0.0)
    mine_max_blocks_per_call: int = Field(24, ge=1)

    # -- crafting -------------------------------------------------------------------------------------------------
    craft_max_steps: int = Field(40, ge=1)
    gather_logs_radius_blocks: float = Field(24.0, gt=0.0)
    pick_up_stations: bool = True
    """Break and pick up the crafting table and furnace after use (they are kit items)."""

    # -- endermen ---------------------------------------------------------------------------------------------------
    enderman_kill_budget: int = Field(36, ge=1)
    """The playbook budgets about 24-36 kills; the supervisor's endermen deadline is the real stop."""
    enderman_wait_ticks: int = Field(400, ge=20)
    enderman_swing_budget: int = Field(12, ge=1)

    @field_validator("survey_pitches", "ore_scan_pitches")
    @classmethod
    def _pitches(cls, v: tuple[float, ...]) -> tuple[float, ...]:
        if not v or any(abs(p) > 89.0 for p in v):
            raise ValueError("pitches must be non-empty and within +-89 degrees")
        return v

    @classmethod
    def from_extras(cls, extras: dict[str, Any]) -> "OverworldConfig":
        raw = extras.get(OVERWORLD_CONFIG_KEY)
        if isinstance(raw, OverworldConfig):
            return raw
        if isinstance(raw, dict):
            return cls.model_validate(raw)
        return cls()


class PortalConfig(BaseModel):
    """Planning and control parameters of the ``portal.*`` set piece."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scaffold_blocks: tuple[str, ...] = NON_FLAMMABLE_SCAFFOLD
    pickaxes: tuple[str, ...] = ("minecraft:diamond_pickaxe", "minecraft:iron_pickaxe", "minecraft:stone_pickaxe", "minecraft:wooden_pickaxe")
    shovels: tuple[str, ...] = ("minecraft:iron_shovel", "minecraft:stone_shovel", "minecraft:wooden_shovel")

    # -- finding lava ---------------------------------------------------------------------------------------------
    lava_scan_step_deg: float = Field(30.0, gt=5.0, le=90.0)
    lava_scan_pitches: tuple[float, ...] = (20.0, 45.0, 5.0)
    lava_approach_steps: int = Field(6, ge=1)
    min_sources: int | None = Field(None, ge=1)
    """Lava sources the pool must show (None: the frame's obsidian count from fact portal.frame)."""

    # -- frame site ------------------------------------------------------------------------------------------------
    site_front_gap_blocks: float = Field(0.5, ge=0.0)
    """Extra gap beyond the risk policy's lava margin between any stand and visible lava."""
    site_search_rings: tuple[int, ...] = (6, 8, 10, 12)
    """Distances (blocks) from the pool's nearest edge at which frame sites are tried."""
    site_max_candidates: int = Field(16, ge=1)
    reservoir_front_blocks: int = Field(4, ge=3, le=8)
    """The one-bucket lava reservoir pit lies this many cells in front of the frame plane (its
    lava surface must stay in reach of the stands and its edge beyond the lava margin)."""
    stand_front_blocks: int = Field(1, ge=1, le=3)
    """Stands for pouring are this many cells in front of the frame plane (1: right at the
    plane, from where the trench's inside faces are seen at a steep angle)."""
    pillar_cell_u: int = Field(1, ge=0, le=3)
    """Frame column in front of which the 2-block pillar for the upper back wall goes up."""
    remove_pillar: bool = True

    # -- casting --------------------------------------------------------------------------------------------------
    recast_budget: int = Field(2, ge=0, le=5)
    """Recasts per cell after a cobblestone / stone / lava result."""
    scoop_attempts: int = Field(3, ge=1)
    pool_stand_max_tries: int = Field(6, ge=1)
    aim_tol_deg: float = Field(0.3, gt=0.0)
    keep_water_bucket: bool = True
    """End the cast holding the water bucket (kit and fall safety), not lava."""

    # -- lighting and base ----------------------------------------------------------------------------------------
    light_attempts: int = Field(3, ge=1)
    lighters: tuple[str, ...] = ("minecraft:flint_and_steel", "minecraft:fire_charge")
    base_max_blocks: float = Field(8.0, gt=0.0)
    """Bed and spare-kit chest within this distance of the portal (phases.yaml portal exit gate: 8)."""

    @field_validator("scaffold_blocks")
    @classmethod
    def _non_flammable(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        bad = [b for b in v if any(k in b for k in ("plank", "_log", "leaves", "wool", "hay", "wood"))]
        if bad:
            raise ValueError(f"scaffold blocks must not burn (gate.portal.scaffold_not_wood): {bad}")
        if not v:
            raise ValueError("at least one scaffold block")
        return v

    @classmethod
    def from_extras(cls, extras: dict[str, Any]) -> "PortalConfig":
        raw = extras.get(PORTAL_CONFIG_KEY)
        if isinstance(raw, PortalConfig):
            return raw
        if isinstance(raw, dict):
            return cls.model_validate(raw)
        return cls()


__all__ = ["NON_FLAMMABLE_SCAFFOLD", "OVERWORLD_CONFIG_KEY", "OverworldConfig", "PORTAL_CONFIG_KEY", "PortalConfig"]
