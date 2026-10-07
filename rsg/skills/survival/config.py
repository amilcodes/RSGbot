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

    # -- threat response (survival.threat_response, check six, fight skills) ---------------
    check_six_max_steps: int = Field(4, ge=1, le=8)
    """Yaw steps of the look-around (each at most ``check_six_step_deg``; a reversal is two)."""
    check_six_step_deg: float = Field(90.0, gt=0.0, le=90.0)
    check_six_fov_margin_deg: float = Field(10.0, ge=0.0, le=30.0)
    """Bearings this close to the edge of the view are not counted as looked at."""
    check_six_bearing_arc_deg: float = Field(30.0, gt=0.0, le=90.0)
    """A hypothesis this narrow (nothing seen) is reported as a bearing only."""
    check_six_scan_pitch_deg: float = Field(10.0, ge=-30.0, le=40.0)
    """Pitch of the look-around steps (slightly down: a mob a block or two away has its centre
    below eye level)."""
    check_six_close_pitch_deg: float = Field(45.0, ge=0.0, le=70.0)
    """Pitch once health dropped during the search (contact: the mob is right next to the player)."""
    check_six_rear_check_blocks: float = Field(8.0, gt=0.0)
    """Seen at once at least this far: look behind once (two steps) to count the others."""
    check_six_contact_steps: int = Field(4, ge=1, le=8)
    """Extra look steps after contact."""
    check_six_look_up_deg: float = Field(40.0, ge=0.0, le=80.0)
    check_six_look_down_deg: float = Field(35.0, ge=0.0, le=80.0)
    check_six_face_tol_deg: float = Field(10.0, gt=0.0, le=30.0)
    plug_layers: int = Field(2, ge=1, le=3)
    """Layers of a tunnel plug or a wall (MC-2310: one block lets corner hits through)."""
    plug_min_gap_blocks: float = Field(2.5, ge=1.5)
    """A plug cell is placed only when the mob is at least this far (it must not stand in the cell)."""
    threat_listen_s: float = Field(10.0, ge=1.0, le=60.0)
    """Sealed or plugged: this long without the class's sound (and without damage) resolves the threat."""
    threat_seal_max_s: float = Field(60.0, ge=10.0, le=600.0)
    """Longest wait for silence behind a seal; still heard then (and no damage): stay sealed and return."""
    blind_settle_s: float = Field(8.0, ge=1.0, le=60.0)
    """Detections unknown: a shield wall that has taken no hit for this long stops and the player seals in
    (pocket or box): quiet cannot be read without detections, and the shield alone never ends it."""
    tunnel_flee_ticks: int = Field(30, ge=0, le=100)
    """1-wide tunnel, threat not localised: a plug that will not take a block has the threat in it. Sprint
    this long the other way (a zombie falls about 4 blocks behind), then plug toward it and behind,
    instead of closing the other end first and leaving the player in a dead end with the mob."""
    threat_walled_quiet_s: float = Field(120.0, ge=0.0, le=600.0)
    """Quiet window asked of the supervisor after a mob was walled off (it may keep groaning behind the wall)."""
    threat_no_damage_s: float = Field(5.0, ge=1.0, le=30.0)
    """Health must not drop for this long after a plug or wall for it to count."""
    threat_stale_hit_s: float = Field(30.0, ge=5.0, le=600.0)
    """A bare hit cue (no class, no subtitle) at least this old, with no health lost since and no hostile
    line on an OK subtitle reading, is answered "no threat" at once (row T3s): the supervisor re-offers an
    alarm's cue after a response ends, and a melee mob would have hit again long before (I1 2026-10-07:
    the same cue re-run three times, 120 s each)."""
    threat_engaged_radius_blocks: float = Field(6.0, gt=0.0)
    """Mobs this close count as engaged (the risk policy caps how many may be at once)."""
    threat_reopen_box: bool = True
    """Reopen a box shelter once the threat is resolved (never at night on the surface)."""
    shelter_lava_gap_blocks: float = Field(4.0, ge=2.0, le=8.0)
    """Before boxing in beside lava: back off until visible lava is this far (cell gap), so no wall, floor
    or interior cell of the box is lava."""
    pocket_depth_blocks: int = Field(3, ge=3, le=6)
    """A refuge dug 1-wide into a wall: this deep, then the way in plugged ``plug_layers`` thick behind."""
    pocket_avoid_half_angle_deg: float = Field(60.0, ge=30.0, le=90.0)
    """A pocket's wall is never within this angle of the threat's bearing or of the nearest lava."""
    pocket_max_wall_blocks: float = Field(16.0, gt=0.0, le=20.0)
    """A wall for a pocket is looked for this far (the F3 targeted block reaches 20)."""
    tunnel_retreat_cells: int = Field(2, ge=1, le=6)
    """Hoglin in a 1-wide tunnel: cells to back off beyond its 1.9-block reach before plugging."""
    axes: tuple[str, ...] = (
        "minecraft:netherite_axe",
        "minecraft:diamond_axe",
        "minecraft:iron_axe",
        "minecraft:stone_axe",
        "minecraft:golden_axe",
        "minecraft:wooden_axe",
    )
    """Weapons, best first: an axe only, never a sword (``gate.weapon.no_sword``)."""
    fight_max_s: float = Field(60.0, ge=5.0, le=300.0)
    fight_shield_beyond_blocks: float = Field(1.5, ge=0.0)
    """Shield up while the target is farther than the entity reach plus this (it is still closing in)."""
    fight_guard_cone_deg: float = Field(12.0, gt=0.0, le=30.0)
    """A piglin, zombified piglin, enderman or golem this close to the line of a swing refuses it."""
    fight_aim_tol_deg: float = Field(8.0, gt=0.0, le=20.0)
    fight_regroup_spread_deg: float = Field(120.0, ge=60.0, le=180.0)
    """Two engaged mobs this far apart in bearing: step across their line so both face the shield."""
    fight_regroup_blocks: float = Field(3.5, gt=0.0, le=8.0)
    fight_max_regroups: int = Field(2, ge=0, le=6)
    fight_cooldown_full: float = Field(0.95, gt=0.5, le=1.0)
    fight_blow_rhythm_ticks: int = Field(20, ge=0, le=60)
    """Counter-timing behind the shield: a melee mob strikes once per this many ticks (the 1.16
    melee attack goal's 20-tick interval; engineering value, unverified per mob). With the shield up
    and a blow just taken or blocked, the swing waits for the window right after the next blow, so
    the shield is back up and blocking (``shield.raise_delay_s``) before the one after. 0: swing as
    soon as the cooldown is full."""
    fight_blow_rhythm_by_class: dict[str, int] = Field(default_factory=lambda: {"slime": 0, "magma_cube": 0, "silverfish": 0})
    """Per-class attack rhythm overriding ``fight_blow_rhythm_ticks`` (0: no counter-timing; a cube's
    contact damage comes every 10 ticks, too fast to time a swing between)."""
    fight_counter_margin_ticks: int = Field(6, ge=0, le=20)
    """Ticks a swing plus the shield's re-raise take (look, attack, re-raise) beyond the raise delay:
    the counter window is ``fight_blow_rhythm_ticks - raise delay - this`` ticks after a blow."""
    shield_wall_clear_blocks: float = Field(4.0, gt=0.0)
    """Shield wall: no threat this close (and none heard) for the quiet time ends it."""
    shield_wall_reaim_deg: float = Field(15.0, gt=0.0, le=60.0)
    shooter_wait_s: float = Field(10.0, ge=1.0, le=60.0)
    """A shooter heard but not seen: shield toward the sound this long waiting for it to show itself."""
    shield_wall_reacquire_reads: int = Field(3, ge=1, le=20)
    """Shield wall: the threat out of view this many reads in a row (or a hit through): look round for it."""
    close_fight_min_health: float = Field(6.0, ge=4.0, le=20.0)
    """The close-contact exception (threat table T4/T16): ONE fightable mob already on top of the player,
    localised, a shield held, Easy, no hazard near, is fought behind the shield down to this health (walking
    away only gives it free hits); below it, the shield only. Every other fight aborts at the risk policy's
    ``retreat_health_hp``."""
    creeper_shield_blocks: float = Field(5.0, gt=0.0)
    """A creeper this close (or hissing): the shield toward it through the fuse instead of running."""
    creeper_shield_min_blocks: float = Field(0.6, gt=0.0)
    """Closer than this (or above the player) the shield's front half-plane may not cover the blast: run."""
    creeper_unseen_bolt_ticks: int = Field(2, ge=0, le=40)
    """A hissing creeper not in view (on top of or right behind the player): sprint this long (0: not at
    all), then turn toward where the arrow puts it and shield. A fall shortens its fuse to under a second
    and the shield needs ``shield.raise_delay_s``: two ticks open a gap the shield half-plane covers."""
    close_threat_blocks: float = Field(4.5, gt=0.0)
    """A threat this close (or a hit taken) leaves no time to build: fight, pillar or shield instead."""
    pillar_min_gap_blocks: float = Field(3.0, gt=0.0)
    """Pillaring needs the nearest melee mob at least this far (a hit mid-jump knocks the player off)."""
    hoglin_pillar_min_blocks: float = Field(6.0, gt=0.0)
    """A hoglin closes fast: pillar only when it is at least this far (a hit mid-pillar launches the player)."""
    hoglin_fight_min_health: float = Field(12.0, ge=6.0, le=20.0)
    """Last resort against a hoglin on top of the player (no tunnel, fungus, pillar or pocket): a shielded
    fight on flat ground with no lava or edge within the wider hoglin margin, only above this health."""
    hoglin_hazard_extra_blocks: float = Field(4.0, ge=0.0, le=10.0)
    """The hoglin last-resort fight needs lava and edges this much farther than an ordinary fight's margin
    (``lava_avoid_margin_blocks`` + 1, ``edge_sneak_margin_blocks`` + 1): its throw carries the player."""
    fire_res_contact_min_health: float = Field(14.0, ge=4.0, le=20.0)
    """Beside lava with a mob in contact, fire resistance is drunk (shield down for 32+ ticks) only above
    this health; below it the shield stays up."""
    pillar_watch_s: float = Field(20.0, ge=1.0, le=300.0)
    """Pillar refuge: how long to stand on the pillar watching once nothing is in reach."""
    fire_resistance_variant: str = "fire_resistance"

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
