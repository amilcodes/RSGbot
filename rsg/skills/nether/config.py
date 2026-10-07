"""Tuning for the Nether skills (control and planning parameters, not game facts).

Game numbers (the lava sea, region size, entity-counter threshold, barter time, blaze cycle,
spawn volume, anger radius ...) come from :class:`~rsg.skills.nether.facts.NetherFacts`.
What lives here are the agent's own choices: which blocks to build with, how many ingots go
through the window per batch, how close to a blaze's charge time the bunker peeks, how far a
search probe point moves. Override per run with a :class:`NetherConfig` (or a dict) in
``SkillContext.extras["nether_config"]``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

CONFIG_EXTRA_KEY = "nether_config"


class NetherConfig(BaseModel):
    """Planning and control parameters of the Nether skills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # -- materials --------------------------------------------------------------------------
    building_blocks: tuple[str, ...] = (
        "minecraft:cobblestone",
        "minecraft:blackstone",
        "minecraft:stone",
        "minecraft:basalt",
        "minecraft:nether_bricks",
        "minecraft:netherrack",
        "minecraft:dirt",
    )
    """Blocks to build with, best first. Portal walls and bridges use only the ones that are
    ghast-proof (``NetherRun.ghast_proof_materials``: blast resistance at least the fact
    ``ghast.min_unbreakable_blast_resistance``); netherrack and dirt serve the other builds."""
    booth_blocks: tuple[str, ...] = ("minecraft:cobblestone", "minecraft:blackstone", "minecraft:stone", "minecraft:basalt", "minecraft:nether_bricks")
    """The booth is built from non-netherrack blocks (research: piglins and ghasts)."""
    cell_blocks: tuple[str, ...] = ("minecraft:cobblestone", "minecraft:blackstone", "minecraft:stone", "minecraft:basalt", "minecraft:nether_bricks", "minecraft:netherrack")
    """The enderman cell: blocks endermen cannot pick up (never nylium, dirt or fungi), ghast-proof
    blocks first (a fireball through the doorway breaks netherrack)."""
    pickaxes: tuple[str, ...] = ("minecraft:diamond_pickaxe", "minecraft:iron_pickaxe", "minecraft:stone_pickaxe", "minecraft:golden_pickaxe", "minecraft:wooden_pickaxe")
    axes: tuple[str, ...] = ("minecraft:iron_axe", "minecraft:stone_axe", "minecraft:golden_axe", "minecraft:wooden_axe")
    """Weapons, best first. Never a sword (gate.weapon.no_sword)."""

    # -- gold --------------------------------------------------------------------------------
    ore_search_rounds: int = Field(4, ge=1, le=20)
    """Look-round-and-mine rounds for nether gold ore (each finds the ore now in view)."""
    piglin_sweep_ticks: int = Field(200, ge=20)
    """Gold is broken only within this many ticks of a full look-round that showed no piglin
    within the anger radius (and again after every walk): the anger needs no line of sight."""

    # -- arrival ----------------------------------------------------------------------------
    arrival_wait_ticks: int = Field(60, ge=0, le=400)
    """Ticks to stay in the portal after arriving while the terrain loads (the portal does not send
    the player back until it is left and re-entered)."""
    wall_portal: bool = True

    # -- structure search ---------------------------------------------------------------------
    counter_threshold: float | None = Field(None, gt=0.0)
    """Calibrated ``b - (M + C)`` threshold (V09 per machine); ``None`` uses the fact (conservative 25)."""
    counter_partial_floor: float = Field(10.0, ge=0.0)
    """Signals from this up to the threshold are 'partial or false': re-test after moving 3-4 chunks."""
    counter_reads: int = Field(3, ge=1, le=20)
    """Readings per probe (median), spaced by ``counter_read_gap_ticks``."""
    counter_read_gap_ticks: int = Field(4, ge=1)
    sweep_step_deg: float = Field(10.0, gt=0.0, le=45.0)
    probe_step_blocks: float = Field(64.0, gt=8.0)
    """Distance between probe points while searching a quadrant (about 4 chunks)."""
    max_probe_points: int = Field(12, ge=1)
    use_pie_chart: bool = True
    pie_descend: tuple[str, ...] = ("tick", "level", "entities", "blockEntities")
    pie_spawner_entry: str = "mob_spawner"
    pie_settle_ticks: int = Field(40, ge=1)
    """Ticks after a render-distance change or a chunk-border step before the chart is read."""
    pie_drop_chunks: int = Field(4, ge=1, le=8)
    """Pie-ray: render distance lowered by this much once the spawner entry shows..."""
    pie_raise_chunks: int = Field(3, ge=1, le=8)
    """... then raised by this much (one less than the drop) before stepping across chunk borders."""
    bastion_distance_default: float = Field(120.0, gt=0.0)
    """Distance assumed for a counter-only bastion bearing (a bearing, not a position: low confidence)."""

    # -- travel ------------------------------------------------------------------------------
    travel_clearance_blocks: int = Field(4, ge=1)
    """Tunnels keep the feet this many blocks above the lava sea (the motor refuses its own minimum below)."""
    travel_segment_blocks: int = Field(16, ge=2, le=64)
    travel_max_hits: int = Field(6, ge=0)
    """Hits taken while travelling before the travel stops (health is checked on every hit)."""
    travel_axis_swaps: int = Field(3, ge=0)
    """How often a blocked leg may be retried with the other axis first."""
    bridge_walls: bool = True
    """Walled bridges (a wall block on both sides of every bridge cell, gate.nether.walled_crossings).
    False never bridges at all: a gap or lava channel then stops the travel (``nether.travel_blocked``);
    there is no unwalled crossing."""
    plant_fungus_on_stop: bool = True
    max_bridge_blocks: int = Field(48, ge=1)

    # -- bastions ----------------------------------------------------------------------------
    chalice_pillar_blocks: int = Field(3, ge=1, le=4)
    """The chalice is mined from a pillar this high (research: 3 blocks keeps melee mobs off)."""
    retreat_after_gold_blocks: float = Field(20.0, ge=0.0)
    """After mining gold with a piglin in range, walk at least this far before anything else."""
    reachable_gold_max: int = Field(12, ge=1)
    classify_min_confidence: float = Field(0.3, ge=0.0, le=1.0)
    """Detector confidence a bastion detection needs before its tags are read (structures far away
    look small: the per-frame risk-policy floor is for close-range decisions)."""
    classify_viewpoints: int = Field(4, ge=1, le=6)
    """Viewpoints at most for a bastion read (here, the approach point, then a quarter probe
    step to either side): looks from one viewpoint are never pooled as independent."""
    approach_bastion_blocks: float = Field(24.0, gt=4.0)
    """How close to the bastion the gold skills walk before looking for gold blocks; also the
    radius the route to the chalice stand keeps from the bastion centre until the chalice side."""

    # -- booth barter -------------------------------------------------------------------------
    batch_ingots: int = Field(4, ge=1, le=16)
    """Ingots dropped through the window per batch (several piglins each pick one up)."""
    booth_min_piglins: int = Field(3, ge=1)
    booth_max_piglin_distance: float = Field(12.0, gt=0.0)
    booth_throw_pitch_deg: float = Field(8.0, ge=-30.0, le=60.0)
    """Pitch of the drop through the head-height window (items land a few blocks out)."""
    batch_wait_margin_ticks: int = Field(40, ge=0)
    """Wait after a batch beyond the examine time (pick-up walk and the throw)."""
    collect_every_ingots: int = Field(40, ge=1)
    """Leave the booth to collect after this many ingots (items despawn after 5 minutes loaded)."""
    collect_radius_blocks: float = Field(8.0, gt=0.0)
    booth_apron_blocks: int = Field(3, ge=1, le=6)
    """Floor checked solid (no lava, no drop) this many blocks out in front of the window, three
    wide: thrown items land there."""
    stalled_batches: int = Field(3, ge=1)
    """Batches in a row without an observed pick-up before the barter is called stalled."""
    pearl_target: int = Field(14, ge=1)
    """Default pearl target (phases.yaml: 14; 16 when eyes will be followed)."""

    # -- endermen ----------------------------------------------------------------------------
    enderman_target_pearls: int = Field(14, ge=1)
    enderman_max_kills: int = Field(36, ge=1)
    """Kill budget per call (spec: about 24-36 kills)."""
    enderman_provoke_margin_ticks: int = Field(4, ge=0)
    enderman_watch_ticks: int = Field(200, ge=1)
    enderman_leg_fraction: float = Field(0.25, ge=0.0, le=0.5)
    """Aim this fraction of the body height above the feet (never the head)."""
    cell_check_ticks: int = Field(1200, ge=100)
    """The hunting cell is looked over (and repaired) this often, and after every hit."""
    ghast_hide_ticks: int = Field(200, ge=20)
    """With a ghast in view the hunting cell's doorway is closed for this long, then reopened and
    checked again (a fireball through the doorway is the cell's one weakness)."""
    enderman_stuck_ticks: int = Field(200, ge=20)
    """An angry enderman that has not come to the doorway in this long (it stands behind a wall)
    is ignored, so the hunt does not wait on it forever."""

    # -- fortress ----------------------------------------------------------------------------
    rod_target: int = Field(7, ge=1)
    bunker_window_gap: int = Field(2, ge=1, le=2)
    """Blocks between the bunker window and the spawner (gate policy: 1-2)."""
    bunker_tunnel_depth: int = Field(1, ge=0, le=2)
    """1-high firing tunnel cells between the fighting position and the window."""
    bunker_max_gap: int = Field(8, ge=1, le=12)
    """Farthest window gap considered when the 1-2-block site is in the open while blazes are about."""
    prefer_policy_gap: bool = False
    """With no blaze in view, build at the gate policy's 1-2-block gap even in the open (a spawner
    within its activation radius spawns at an unknown moment: off by default)."""
    peek_margin_ticks: int = Field(25, ge=0)
    """Hide when a blaze has been in view this long before its charge (fact) completes."""
    hide_ticks: int = Field(10, ge=1)
    """Ticks spent hidden in the side nook (a blaze's charge resets the moment sight breaks)."""
    reach_margin_blocks: float = Field(0.25, ge=0.0)
    swing_aim_tol_px: float = Field(6.0, gt=0.0)
    fight_poll_ticks: int = Field(2, ge=1)
    max_rod_trips: int = Field(8, ge=1)
    rod_collect_every_ticks: int = Field(4000, ge=200)
    """Collect dropped rods at least this often (items despawn after 6,000 loaded ticks)."""
    collect_quiet_ticks: int = Field(60, ge=0)
    """No blaze in view for this long before the bunker floor is opened to fetch rods."""
    max_fight_ticks: int = Field(44_000, ge=200)
    """Longest fight; it also ends ``fight_reserve_ticks`` before the call's tick budget does."""
    fight_reserve_ticks: int = Field(1500, ge=0)
    """Ticks kept back from the call budget for the last rod trip and the inventory read."""
    hide_when_charging: int = Field(2, ge=1)
    """Step into the nook when this many blazes in view are charging (research: two or more and
    no potion that stops fireballs); with the shield down, also before one blaze's charge ends."""
    seal_window_while_building: bool = True
    """Build the bunker with its window closed and the spawner-facing cells first, then open the
    window once the bunker is verified (blazes lose sight of the builder early)."""
    engage_on_approach: bool = False
    """Hold and fight (instead of walking on behind the shield) while a blaze is in view on the
    way to the bunker site. Off by default: in the sim the hold kept the player in view longer."""
    engage_max_ticks: int = Field(1200, ge=20)
    """Longest hold-and-fight before the approach or the build moves on (blazes in view)."""
    break_sight_ticks: int = Field(40, ge=1)
    """Out of every blaze's view (stepped back or behind a placed block) for this long before the
    approach or the build goes on (a blaze's charge resets the moment sight breaks)."""
    heal_margin_hp: float = Field(6.0, ge=0.0)
    """After a retreat, heal to the retreat threshold plus this much before going back."""
    leave_after_bunker: bool = False
    """Walk out of the spawner's activation radius after the fight (default: the supervisor decides)."""
    approach_peek_ticks: int | None = Field(None, ge=1)
    """Override of the approach exposure limit (default: the fact charge time minus the margin)."""

    # -- exit --------------------------------------------------------------------------------
    portal_transit_ticks: int = Field(400, ge=1)
    exit_travel_switch_blocks: float = Field(24.0, gt=4.0)
    """Farther than this from the home portal the fixed-height Nether travel is used; nearer, a
    plain walk (the portal may sit below the travel height)."""

    @classmethod
    def from_extras(cls, extras: dict[str, Any]) -> "NetherConfig":
        """The config in ``extras["nether_config"]`` (a model or a dict), else the defaults."""
        raw = extras.get(CONFIG_EXTRA_KEY)
        if isinstance(raw, NetherConfig):
            return raw
        if isinstance(raw, dict):
            return cls.model_validate(raw)
        return cls()


__all__ = ["CONFIG_EXTRA_KEY", "NetherConfig"]
