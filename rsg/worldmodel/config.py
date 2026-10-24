"""Tunables of the world model.

Everything here is an *engineering* parameter (freshness windows, confidence decay,
merge radii, dedupe windows). Game numbers (despawn time, movement speed bounds, the
Nether freeze) are never literals: they come from the :class:`~rsg.core.knowledge.FactBase`
through the fact ids named below, and the model fails closed (explicit UNKNOWN) when a
needed fact is missing.

Freshness bounds are measured in game ticks of the agent's IGT estimate (the stamp
tick), falling back to wall time x 20 when a stamp has no tick. Paused time does not
age a reading because IGT does not advance while paused.
"""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.ledger import CoordKind
from rsg.core.observation import ChatKind, ObsChannel


class ChannelFreshness(BaseModel):
    """Freshness policy of one observation channel.

    ``fresh_ticks``
        A known value may be carried over (keeping its status and original stamp) for
        this many ticks after it was last observed while the channel reports UNKNOWN.
    ``expire_ticks``
        Between ``fresh_ticks`` and ``expire_ticks`` the carried value is reported
        STALE with confidence multiplied by ``stale_confidence_factor``. After it the
        carried value is dropped and the channel's current (unknown) reading is used.
        ``0`` disables carry-over entirely (momentary channels such as the death screen).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fresh_ticks: int = Field(ge=0)
    expire_ticks: int = Field(ge=0)
    stale_confidence_factor: float = Field(default=0.5, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _order(self) -> "ChannelFreshness":
        if self.expire_ticks < self.fresh_ticks:
            raise ValueError("expire_ticks must be >= fresh_ticks")
        return self


DEFAULT_FRESHNESS: dict[ObsChannel, ChannelFreshness] = {
    ObsChannel.F3: ChannelFreshness(fresh_ticks=10, expire_ticks=60),
    ObsChannel.PIE_CHART: ChannelFreshness(fresh_ticks=60, expire_ticks=200),
    ObsChannel.HUD: ChannelFreshness(fresh_ticks=10, expire_ticks=40),
    ObsChannel.SCREEN: ChannelFreshness(fresh_ticks=4, expire_ticks=10),
    ObsChannel.DETECTIONS: ChannelFreshness(fresh_ticks=6, expire_ticks=20),
    ObsChannel.HAZARDS: ChannelFreshness(fresh_ticks=6, expire_ticks=20),
    ObsChannel.SUBTITLES: ChannelFreshness(fresh_ticks=20, expire_ticks=60),
    ObsChannel.CHAT: ChannelFreshness(fresh_ticks=20, expire_ticks=100),
    ObsChannel.BOSSBAR: ChannelFreshness(fresh_ticks=20, expire_ticks=100),
    ObsChannel.EYE_TRACK: ChannelFreshness(fresh_ticks=20, expire_ticks=60),
    ObsChannel.DEATH: ChannelFreshness(fresh_ticks=0, expire_ticks=0),
    ObsChannel.AUDIO: ChannelFreshness(fresh_ticks=4, expire_ticks=10),
}
"""Per-channel defaults (ticks). Momentary channels (death) are never carried over."""

REMOTE_PROPOSAL_KINDS: frozenset[CoordKind] = frozenset(
    {
        CoordKind.VILLAGE,
        CoordKind.SHIPWRECK,
        CoordKind.BURIED_TREASURE,
        CoordKind.RUINED_PORTAL,
        CoordKind.LAVA_POOL,
        CoordKind.CAVE_LAVA,
        CoordKind.BASTION,
        CoordKind.FORTRESS,
        CoordKind.BLAZE_SPAWNER,
        CoordKind.WARPED_FOREST,
        CoordKind.STRONGHOLD_ESTIMATE,
        CoordKind.STRONGHOLD_ENTRANCE,
        CoordKind.PORTAL_ROOM,
        CoordKind.HAZARD,
        CoordKind.WAYPOINT,
    }
)
"""Kinds whose proposals are estimates of remote places (bearing + distance, triangulation).

They are anchored by an F3 fix taken near the proposal time but need not lie near it.
Every other kind (chests, beds, portals the agent stands in) must lie within
``proposal_local_radius_blocks`` of that fix."""

WORLDMODEL_ONLY_KINDS: frozenset[CoordKind] = frozenset(
    {CoordKind.DEATH_POINT, CoordKind.EYE_THROW, CoordKind.WORLD_SPAWN}
)
"""Kinds recorded only by the world model itself from readings; proposals are retired."""

SINGLETON_KINDS: frozenset[CoordKind] = frozenset({CoordKind.STRONGHOLD_ESTIMATE, CoordKind.BED_SPAWN})
"""Kinds where a newly accepted entry supersedes (retires) the older accepted ones."""

DEFAULT_MERGE_RADIUS: dict[CoordKind, float] = {
    CoordKind.BASTION: 48.0,
    CoordKind.FORTRESS: 48.0,
    CoordKind.VILLAGE: 48.0,
    CoordKind.WARPED_FOREST: 48.0,
    CoordKind.SHIPWRECK: 16.0,
    CoordKind.RUINED_PORTAL: 12.0,
    CoordKind.LAVA_POOL: 8.0,
    CoordKind.CAVE_LAVA: 8.0,
    CoordKind.BLAZE_SPAWNER: 6.0,
    CoordKind.STRONGHOLD_ENTRANCE: 8.0,
    CoordKind.PORTAL_ROOM: 8.0,
}
"""Accepted-entry merge radius (horizontal blocks) per kind; other kinds use
``default_merge_radius_blocks``. Singleton kinds are never merged (they supersede)."""

DEFAULT_THREAT_CLASSES: tuple[str, ...] = (
    "entity.minecraft.creeper",
    "entity.minecraft.zombie",
    "entity.minecraft.husk",
    "entity.minecraft.drowned",
    "entity.minecraft.skeleton",
    "entity.minecraft.stray",
    "entity.minecraft.spider",
    "entity.minecraft.cave_spider",
    "entity.minecraft.witch",
    "entity.minecraft.enderman",
    "entity.minecraft.blaze",
    "entity.minecraft.ghast",
    "entity.minecraft.magma_cube",
    "entity.minecraft.wither_skeleton",
    "entity.minecraft.piglin",
    "entity.minecraft.piglin_brute",
    "entity.minecraft.hoglin",
    "entity.minecraft.zoglin",
    "entity.minecraft.zombified_piglin",
    "entity.minecraft.silverfish",
    "entity.minecraft.slime",
    "entity.minecraft.phantom",
    "entity.minecraft.pillager",
    "entity.minecraft.vindicator",
    "entity.minecraft.ender_dragon",
    "entity.minecraft.end_crystal",
    "entity.minecraft.fireball",
    "entity.minecraft.small_fireball",
    "hitbox.dragon",
    "hazard.",
)
"""Detection class prefixes listed as threats in the digest. Category names, not numbers."""


class WorldModelConfig(BaseModel):
    """All world-model tunables. Defaults are conservative; see the module docstring."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # --- freshness ------------------------------------------------------------------------------
    freshness: dict[ObsChannel, ChannelFreshness] = Field(default_factory=lambda: dict(DEFAULT_FRESHNESS))
    low_confidence_threshold: float = Field(default=0.5, ge=0.0, le=1.0)

    # --- dead reckoning (position / facing / dimension) ------------------------------------------
    dr_speed_fact_ids: tuple[str, ...] = ("movement.sprint_jump_speed", "movement.sprint_speed", "boat.water_speed")
    """Facts (blocks per second) whose maximum bounds horizontal motion between fixes.
    Without any of them dead reckoning is disabled and position goes UNKNOWN without F3."""
    dr_speed_margin: float = Field(default=1.25, ge=1.0)
    dr_extrapolation_ticks: int = Field(default=10, ge=0)
    dr_velocity_max_fix_gap_ticks: int = Field(default=20, ge=1)
    dr_radius_scale_blocks: float = Field(default=8.0, gt=0.0)
    dr_max_ticks: int = Field(default=600, ge=0)
    dr_max_radius_blocks: float = Field(default=64.0, gt=0.0)
    facing_dr_half_life_ticks: float = Field(default=40.0, gt=0.0)
    dimension_dr_max_ticks: int = Field(default=6000, ge=0)
    dimension_dr_confidence_factor: float = Field(default=0.9, ge=0.0, le=1.0)
    dimension_dr_half_life_ticks: float = Field(default=600.0, gt=0.0)
    """Past the F3 channel's ``expire_ticks`` the held dimension is STALE and its confidence
    halves every this many ticks (a one-frame portal loading screen can be missed)."""
    dimension_confirm_fixes: int = Field(default=2, ge=1)
    """F3 fixes in a new dimension needed to accept a dimension change (and record the
    portal pair) when no loading screen was seen. One misread dimension line is not a transit."""
    dr_vertical_speed_fact_ids: tuple[str, ...] = ("movement.terminal_fall_speed",)
    """Facts (blocks per second) bounding vertical motion between fixes. Without one the
    dead-reckoned ``y`` is unbounded once the player was moving vertically or the fix is
    older than ``dr_extrapolation_ticks`` (the position is then capped at LOW_CONFIDENCE)."""
    dr_vertical_still_blocks_per_tick: float = Field(default=0.05, ge=0.0)
    block_only_confidence_factor: float = Field(default=0.8, ge=0.0, le=1.0)
    jump_tolerance_blocks: float = Field(default=2.0, ge=0.0)
    jump_confidence_factor: float = Field(default=0.4, ge=0.0, le=1.0)
    fix_history_ticks: int = Field(default=400, ge=1)

    # --- inventory ------------------------------------------------------------------------------
    min_slot_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    full_read_requires_cursor: bool = True
    full_read_max_unread: int = Field(default=0, ge=0, le=8)
    """A full read may leave up to this many armour / main / hotbar / offhand slots unread (an item the icon library
    cannot name, such as an entity-model shield, bed or chest without a captured template) and still establish the
    inventory: the counts are then lower bounds by those slots. 0: every slot must be read (the strict default). Live
    2026-10-24: one offhand shield kept the inventory unknown for every restarted attempt (0 of ~40k views)."""
    armor_baseline_max_ticks: int = Field(default=40, ge=0)
    """A kept armour read needs a HUD armour value within this many ticks of it (the
    baseline that later HUD changes are compared with); otherwise it is dropped."""

    # --- coordinate book -----------------------------------------------------------------------
    portal_fix_max_age_ticks: int = Field(default=200, ge=0)
    portal_stale_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    portal_merge_radius_blocks: float = Field(default=4.0, ge=0.0)
    proposal_anchor_window_ticks: int = Field(default=100, ge=0)
    proposal_local_radius_blocks: float = Field(default=8.0, ge=0.0)
    default_merge_radius_blocks: float = Field(default=3.0, ge=0.0)
    merge_radius: dict[CoordKind, float] = Field(default_factory=lambda: dict(DEFAULT_MERGE_RADIUS))
    remote_kinds: frozenset[CoordKind] = REMOTE_PROPOSAL_KINDS
    bed_reach_blocks: float = Field(default=6.0, ge=0.0)
    bed_targeted_max_age_ticks: int = Field(default=60, ge=0)
    bed_player_position_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    bed_late_fix_max_ticks: int = Field(default=20, ge=0)
    """When the respawn message is read with no usable position, an F3 fix this soon after
    it places the bed at the player (low confidence); later fixes do not."""
    respawn_set_keys: tuple[str, ...] = ("block.minecraft.set_spawn",)
    spawn_cleared_keys: tuple[str, ...] = ("block.minecraft.spawn.not_valid",)
    watched_chat_kinds: tuple[ChatKind, ...] = (ChatKind.SYSTEM,)
    """Only lines of these kinds can resolve to a watched key (both 1.16.1 messages are
    system messages). A player chat line, title or action bar with the same text is ignored."""
    chat_dedupe_tolerance_ticks: float = Field(default=40.0, ge=0.0)
    chat_continuity_ticks: float = Field(default=240.0, ge=0.0)
    """Without age estimates, a line seen again within this many game ticks is the same
    line. The 1.16.1 chat HUD ages lines in client ticks (200-tick on-screen lifetime) and
    does not age them while the game is paused, so all chat windows are in IGT ticks."""
    chat_memory_ticks: float = Field(default=600.0, gt=0.0)
    bed_proposal_max_age_ticks: int = Field(default=600, ge=0)
    world_spawn_max_tick: int = Field(default=200, ge=0)
    eye_fix_max_age_ticks: int = Field(default=40, ge=0)
    container_match_radius_blocks: float = Field(default=6.0, ge=0.0)

    # --- death ---------------------------------------------------------------------------------
    death_confirm_frames: int = Field(default=2, ge=1)
    """Consecutive fresh frames showing death (a DEATH screen or ``DeathInfo.dead``) needed
    before the death edge is acted on. One misclassified frame never empties the ledger."""
    respawn_confirm_frames: int = Field(default=2, ge=1)
    """Consecutive frames showing the player alive (a game screen or ``DeathInfo.dead=False``
    together with a fresh HUD or F3 read, or an F3 fix far from the body) needed for a respawn.
    UNKNOWN and LOADING screens never count."""
    death_confirm_window_ticks: int = Field(default=40, ge=0)
    """A pending (unconfirmed) death edge older than this is dropped."""
    death_rearm_ticks: int = Field(default=200, ge=0)
    death_rearm_radius_blocks: float = Field(default=4.0, ge=0.0)
    """After a respawn that no F3 fix has placed away from the death point, a new death edge
    within ``death_rearm_ticks`` and this radius of the last death point is the same death."""
    death_fix_max_age_ticks: int = Field(default=100, ge=0)
    death_max_uncertainty_blocks: float = Field(default=64.0, gt=0.0)
    """No death position is recorded when its horizontal uncertainty (last fix or dead
    reckoned) exceeds this; below it the uncertainty is recorded with the point."""
    lava_overlay_inference_ticks: int = Field(default=60, ge=0)
    death_attr_refresh_ticks: int = Field(default=20, ge=1)
    despawn_fact_id: str = "items.despawn_ticks_loaded"
    nether_freeze_fact_id: str = "nether.frozen_while_player_in_overworld"
    freeze_requires_f3_dimension_within_ticks: int = Field(default=60, ge=0)
    """The Nether freeze (a non-running clock) is applied only when the player's dimension
    comes from an F3 read at most this old; otherwise the clock runs (conservative)."""
    despawn_certain_radius_blocks: float = Field(default=32.0, ge=0.0)
    """The *certain* loaded-time clock (the one that may retire a death point as despawned)
    runs only while the player is dead on the spot, or in the death point's dimension with
    the position (plus its uncertainty) within this radius of the point."""

    # --- digest / misc -------------------------------------------------------------------------
    threat_classes: tuple[str, ...] = DEFAULT_THREAT_CLASSES
    digest_max_threats: int = Field(default=8, ge=0)
    digest_max_entries_per_kind: int = Field(default=3, ge=1)
    strict: bool = False
    """Re-raise errors inside update sub-steps (tests). Off at run time: a world-model bug
    degrades that step (counted in ``diagnostics()``) instead of stopping perception."""
    drive_loading_clock: bool = False
    """When True the world model calls ``GameClock.begin_loading/end_loading`` on LOADING
    screens. Off by default: the runner normally owns that wiring."""

    def freshness_for(self, channel: ObsChannel) -> ChannelFreshness:
        return self.freshness.get(channel, DEFAULT_FRESHNESS.get(channel, ChannelFreshness(fresh_ticks=0, expire_ticks=0)))

    def merge_radius_for(self, kind: CoordKind) -> float:
        return self.merge_radius.get(kind, self.default_merge_radius_blocks)
