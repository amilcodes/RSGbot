"""Tuning for the Overworld and portal skills (control and planning parameters, not game facts).

Game numbers (iron height, golem pillar height, treasure offset, smelting time, water flow,
cast time box ...) come from :class:`~rsg.skills.overworld.facts.FieldFacts`. What lives here
are the agent's own choices: which blocks scaffold a frame, how far to look, how many swings
to try, which loot is worth a slot. Override per run with a model or dict in
``SkillContext.extras["overworld_config"]`` / ``extras["portal_config"]``.
"""

from __future__ import annotations

from typing import Literal, Any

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
    survey_blind_abort_captures: int = Field(3, ge=0, le=64)
    """Stop the look early when this many captures in a row, with none readable yet, had the
    detection channel unreadable (0 disables): a channel that is structurally unreadable (no
    detector weights: classical CV is capped below the snapshot confidence floor) would
    otherwise burn the whole look box, ~12 s IGT at every spawn (live S1 2026-10-07)."""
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
    pickaxe_floor_uses: int = Field(8, ge=0, le=64)
    """The only pickaxe held is never mined below this many uses left (fact ``tool.durability`` minus its damage)
    unless a replacement pickaxe can be crafted from what is held plus the block being mined
    (:mod:`rsg.skills.overworld.wear`). 8 keeps enough for the 3 cobblestone of a stone pickaxe, with margin, once
    the sticks are found. 0 turns the floor off."""

    # -- crafting -------------------------------------------------------------------------------------------------
    craft_max_steps: int = Field(40, ge=1)
    craft_max_passes: int = Field(16, ge=1, le=64)
    """Plan, run the first runnable step, re-read the inventory and re-plan, at most this often."""
    gather_logs_radius_blocks: float = Field(24.0, gt=0.0)
    gather_any_wood: bool = True
    """A log gather step accepts any Overworld wood (the plan names oak; the goal graph then plans
    the held wood's planks). Live 2026-10-06: spawns stand among birch / spruce as often as oak."""
    explore_legs: int = Field(6, ge=0, le=20)
    """When nothing of a gather source is in view, walk this many legs and look again."""
    explore_leg_blocks: float = Field(14.0, gt=2.0, le=40.0)
    explore_scan_pitches: tuple[float, ...] = (-8.0, 5.0)
    stone_dig_max_steps: int = Field(14, ge=0, le=40)
    stone_dig_rechecks: int = Field(4, ge=0, le=10)
    """A staircase step stopped by motor.hazards_unreadable (an opened cell outside the verified view) is re-run this often."""
    """Staircase steps dug to expose stone for cobblestone when none is around the feet (each step
    clears three blocks of the front column; stone there drops cobblestone)."""
    pick_up_stations: bool = True
    """Break and pick up the crafting table and furnace after use (they are kit items)."""
    station_pickup_reserve_s: float = Field(8.0, ge=0.0, le=120.0)
    """A station is picked up only while at least this much game time of the call's budget is left (a break by hand
    and the count-verified pickup take about 4-5 s). The kit is already made then: a pick-up the budget cut turned a
    made kit into ``core.timeout`` (eval 2026-10-08: 42 of 56 timed-out crafts held the item). One left standing
    stays in the station memory and is used or carried by the next call."""
    station_walk_back_b: float = Field(16.0, ge=0.0, le=64.0)
    station_walk_back_dy: int = Field(2, ge=0, le=16)
    """A remembered station (one an earlier call left standing) is a short walk back, and counts as held for planning,
    only within ``station_walk_back_b`` blocks horizontally and ``station_walk_back_dy`` blocks up or down of the feet
    (:func:`rsg.skills.overworld.kit.station_near`). A farther one (the surface table above a staircase pit) counts
    only when a new one cannot be made from what is held (craft_kit), and never for the pickaxe wear floor's
    replacement path (review 2026-10-08 [early-fixes]: a table FIX-1's budget reserve left at the surface made the
    next craft walk 52 s and fail ``overworld.no_station`` with the logs and planks for a new one held)."""

    # -- early-game study: R4 the any-stance collect loop (commander.collect_loop; rsg/skills/overworld/collect.py) ---
    collect_reach_margin: float = Field(0.5, ge=0.0, le=1.5)
    """A stance is chosen when the eye is within the block reach (fact player.block_reach, 4.5 in 1.16.1) minus this
    margin of the nearest point of the target's box: the aim lands on a face point, not on the nearest corner."""
    collect_max_up: int = Field(1, ge=0, le=1)
    """Stances at most this many blocks above the feet (a step the walk jumps onto)."""
    collect_max_down: int = Field(3, ge=0, le=3)
    """Stances at most this many blocks below the feet: the way down stays a harmless fall (3 blocks, rsg.motor.physics)."""
    collect_pillar_max: int = Field(1, ge=0, le=2)
    """Blocks pillared up at a stance when no ground stance reaches the target (a log above reach)."""
    collect_pillar_items: tuple[str, ...] = ("minecraft:dirt", "minecraft:cobblestone", "minecraft:netherrack", "minecraft:stone", "minecraft:andesite", "minecraft:diorite", "minecraft:granite")
    """Blocks a stance pillar is built from, first held first (never logs or planks: they are what is gathered)."""
    collect_stance_tries: int = Field(5, ge=1, le=12)
    """Stances walked to for one target before the route is given up (it is then fruitless and the target blacklisted)."""
    collect_stance_probes: int = Field(8, ge=0, le=32)
    """F3 floor probes spent per target on candidate stances before walking (a stance over air is skipped)."""
    collect_soft_breaks: int = Field(6, ge=0, le=16)
    """Soft blocks (leaves, dirt, wood) broken on the crosshair line before one target; never counted against the break budget."""
    collect_walk_breaks: int = Field(6, ge=0, le=16)
    """Soft blocks broken walking to one stance (leaves at head height under a low canopy)."""

    # -- early-game study: R5 pending drops (commander.pending_drops; rsg/skills/overworld/drops.py) ------------------
    drop_anticipate_ticks: int = Field(5, ge=0, le=40)
    """After a break the item is in the air or settling this long before the first count read (their 250 ms)."""
    drop_fall_ticks: int = Field(20, ge=0, le=80)
    """Extra wait for a drop that falls two blocks or more down an opened column (a log high on a trunk)."""
    drop_step_ticks: int = Field(8, ge=2, le=40)
    """Wait at each stand point round the landing cell before the count is read again (pickup delay is 10 ticks)."""
    drop_unseen_ticks: int = Field(30, ge=10, le=120)
    """When the HUD cannot show the gain (no partial stack of the item and no empty slot on the hotbar), standing in
    pickup range this long counts the drop as picked up, unconfirmed until one inventory read (their 1.5 s settle)."""
    drop_abandon_ticks: int = Field(60, ge=10, le=400)
    """Standing in pickup range of the landing cell this long without a gain abandons the drop; the cell is blacklisted for drops."""
    drop_pending_max: int = Field(2, ge=1, le=4)
    """Drops that may stay pending while the loop breaks on: only when every landing cell is within pickup range of the stance."""
    drop_fall_probe_max: int = Field(6, ge=0, le=16)
    """F3 probes down the opened column below a broken cell to infer where its drop lands."""
    drop_roll_probe_max: int = Field(16, ge=0, le=48)
    """F3 probes along the fall line from the landing cell (lower open neighbours the drop may have rolled or fallen into)."""
    drop_pickup_h_b: float = Field(1.4, gt=0.5, le=2.0)
    drop_pickup_up_b: float = Field(2.3, gt=1.0, le=3.0)
    drop_pickup_down_b: float = Field(0.75, ge=0.0, le=1.5)
    """The 1.16 item pickup box (the player's box inflated by 1, 0.5, 1; an item is 0.25 high) as reach from the feet to
    the landing cell's floor: horizontal to its centre, up to the item's bottom (1.8 + 0.5), down to the feet (0.5 + 0.25).
    A drop beyond it cannot be picked up by standing here."""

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
    cave_lava_scan_pitches: tuple[float, ...] = (45.0, 65.0, 80.0, 25.0)
    """Pitches of the cave-lava look: from the band just above the flooded layer the lava lies
    below the feet, so the look is down first."""
    lava_approach_steps: int = Field(6, ge=1)
    view_climb_blocks: int = Field(2, ge=0, le=4)
    """No lava in view but a cue that some is close (F3 block light, lava sounds): pillar up this many blocks, one at a
    time, and look again (a pool above the eye behind its rim; see ``portal.skills.look_from_above``)."""
    pool_verify_max_looks: int = Field(24, ge=0, le=96)
    """F3 looks per sweep that verify pixel-seen lava and grow the pool through the neighbours of verified cells
    (rsg.skills.portal.scan.verify_lava): a live pixel hazard reading gives estimates, never cells."""
    min_sources: int | None = Field(None, ge=1)
    """Lava sources the pool must show (None: the frame's obsidian count from fact portal.frame)."""

    # -- frame site ------------------------------------------------------------------------------------------------
    site_mode: Literal["build", "search"] = "build"
    """``build`` (default): the speedrunners' way - a frame plane on the player's side of the pool at a fixed distance
    and orientation; its floor pad and mould are BUILT (holes and water filled, anything in the frame, interior and
    access dug) whatever the terrain; the terrain search below only when no built site works. ``search``: the terrain
    search alone (the pre-2026-10-09 path)."""
    built_site_rings: tuple[int, ...] = (5, 6, 4)
    """Distances (blocks) from the pool's edge to the frame plane of a built site, in the order tried (5 first: one
    unread column of the pool still leaves the stands outside the lava margin; 4 is the least that keeps them out)."""
    built_site_tries: int = Field(8, ge=1)
    """Built sites considered (two per side of the pool, the player's side first; light ones before heavy ones, see
    ``portal.skills.rank_by_work``) before the terrain search."""
    site_front_gap_blocks: float = Field(0.5, ge=0.0)
    """Extra gap beyond the risk policy's lava margin between any stand and visible lava."""
    site_search_rings: tuple[int, ...] = (6, 8, 10, 12)
    """Distances (blocks) from the pool's nearest edge at which frame sites are tried."""
    site_max_candidates: int = Field(16, ge=1)
    site_max_repairs: int = Field(8, ge=0)
    """No candidate usable as found: the site whose cells read so far need the fewest repairs (floor holes filled with a
    scaffold block, blocks a pickaxe breaks dug out of the frame plane and its access; never lava, water or obsidian)
    is repaired when it needs at most this many (live S2 064548 / 065746: all 16 sites rejected for one hole or an
    earlier attempt's scaffold block). 0: no repairs."""
    site_repair_tries: int = Field(3, ge=0)
    """Sites the repair pass walks to before build_portal gives up (portal.no_site)."""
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
    contact_water_max_ticks: int | None = Field(None, ge=1)
    """Longest a contact water source outside the trench may stand (pour to scoop) before the
    cast stops (``portal.water_window``). None: fact ``fluid.water_flow_interval_ticks`` times
    ``reservoir_front_blocks - 1``, the time in which flowing water could not reach the
    reservoir pit. Pause-stepping keeps the window to the action steps; without it (the
    realtime tier) the agent's latency adds to it and this guard stops the cast."""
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
