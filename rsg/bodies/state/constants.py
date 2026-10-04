"""Client display and player-geometry numbers the state body needs, looked up FactBase-first.

The state body reproduces what the vanilla 1.16.1 client would show, so it needs a handful of
client-side numbers (the F3 targeted-block ray length, the entity render base distance, the
subtitle and chat display windows, the air supply, the player's eye heights and reach). None of
them is in ``rsg/core/data/facts_core.yaml`` yet. Rather than scattering literals, every such
number is declared ONCE here as a :class:`ProposedFact` with its source URL, and read through
:func:`fact_num`, which returns the FactBase value as soon as the fact exists there (see the core
change request in ``docs/modules/body_state.md``) and the declared default until then.

Harness parameters that are design choices, not game numbers (camera slew limits, ray-grid size,
surface budget), live in :class:`StateBodyTuning`.
"""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import FactBase


@dataclass(frozen=True)
class ProposedFact:
    """A 1.16.1 number the state body needs that the core fact base does not carry yet."""

    fact_id: str
    default: float
    unit: str
    source_url: str
    note: str


PROPOSED_FACTS: dict[str, ProposedFact] = {
    f.fact_id: f
    for f in (
        ProposedFact(
            "f3.targeted_block_range",
            20.0,
            "blocks",
            "https://minecraft.wiki/w/Debug_screen",
            "The F3 'Targeted Block' / 'Targeted Fluid' lines use a crosshair ray of this length.",
        ),
        ProposedFact(
            "render.entity_base_distance",
            64.0,
            "blocks",
            "https://minecraft.wiki/w/Options#Video_settings",
            "Entity.shouldRender: average box side x this x the Entity Distance scaling.",
        ),
        ProposedFact(
            "render.block_entity_distance",
            64.0,
            "blocks",
            "https://minecraft.wiki/w/Block_entity",
            "Default block-entity renderer distance (spawner cages, chests): the pie-chart signal range.",
        ),
        ProposedFact(
            "hud.subtitle_display_s",
            3.0,
            "seconds",
            "https://minecraft.wiki/w/Subtitles",
            "A subtitle line stays on screen this long after the sound was last heard.",
        ),
        ProposedFact(
            "hud.chat_display_s",
            10.0,
            "seconds",
            "https://minecraft.wiki/w/Chat",
            "Closed-chat lines fade out this long after arrival.",
        ),
        ProposedFact(
            "hud.actionbar_display_s",
            3.0,
            "seconds",
            "https://minecraft.wiki/w/Commands/title",
            "Action-bar (overlay) messages stay this long.",
        ),
        ProposedFact(
            "hud.title_display_s",
            5.0,
            "seconds",
            "https://minecraft.wiki/w/Commands/title",
            "Default title timing: fade-in 10 + stay 70 + fade-out 20 ticks.",
        ),
        ProposedFact(
            "player.max_air_ticks",
            300.0,
            "ticks",
            "https://minecraft.wiki/w/Drowning",
            "Air supply of a player (15 s); the HUD shows it as bubbles.",
        ),
        ProposedFact(
            "hud.air_bubbles",
            10.0,
            "bubbles",
            "https://minecraft.wiki/w/Heads-up_display",
            "Bubbles in the full air bar.",
        ),
        ProposedFact(
            "player.eye_height",
            1.62,
            "blocks",
            "https://minecraft.wiki/w/Player",
            "Eye height above the feet while standing.",
        ),
        ProposedFact(
            "player.eye_height_sneaking",
            1.27,
            "blocks",
            "https://minecraft.wiki/w/Sneaking",
            "Eye height above the feet while sneaking (1.14+).",
        ),
        ProposedFact(
            "player.block_reach",
            4.5,
            "blocks",
            "https://minecraft.wiki/w/Player#Reach",
            "Survival block-interaction reach.",
        ),
        ProposedFact(
            "player.entity_reach",
            3.0,
            "blocks",
            "https://minecraft.wiki/w/Player#Reach",
            "Survival entity-attack reach.",
        ),
        ProposedFact(
            "player.item_use_cooldown_ticks",
            4.0,
            "ticks",
            "https://minecraft.wiki/w/Controls#Use_item",
            "Holding the use button repeats the use every 4 ticks unless an item is being used (MinecraftClient.itemUseCooldown).",
        ),
        ProposedFact(
            "player.block_break_cooldown_ticks",
            5.0,
            "ticks",
            "https://minecraft.wiki/w/Breaking#Speed",
            "Survival delay after a block breaks before a held attack starts on the next block.",
        ),
        ProposedFact(
            "world.min_y",
            0.0,
            "block y",
            "https://minecraft.wiki/w/Altitude",
            "Lowest block layer in 1.16.1 (every dimension).",
        ),
        ProposedFact(
            "world.max_y",
            255.0,
            "block y",
            "https://minecraft.wiki/w/Altitude",
            "Highest block layer in 1.16.1 (build limit 256 layers).",
        ),
        ProposedFact(
            "options.render_distance_min",
            2.0,
            "chunks",
            "https://minecraft.wiki/w/Options#Video_settings",
            "Smallest render distance F3+Shift+F reaches.",
        ),
        ProposedFact(
            "options.render_distance_max",
            32.0,
            "chunks",
            "https://minecraft.wiki/w/Options#Video_settings",
            "Largest render distance F3+F reaches (64-bit Java).",
        ),
        ProposedFact(
            "server.time_packet_interval_ticks",
            20.0,
            "ticks",
            "https://minecraft.wiki/w/Java_Edition_protocol#Update_Time",
            "The server sends the world age and time of day once every 20 ticks.",
        ),
        ProposedFact(
            "subtitles.front_cone_cos",
            0.5,
            "cosine",
            "https://minecraft.wiki/w/Subtitles",
            "Sounds whose direction is within this cosine of the view show no arrow (SubtitlesHud).",
        ),
    )
}


def fact_num(facts: FactBase | None, fact_id: str) -> float:
    """Numeric value of ``fact_id``: the FactBase entry when present, else the declared default."""
    if facts is not None and fact_id in facts:
        return facts.num(fact_id)
    try:
        return PROPOSED_FACTS[fact_id].default
    except KeyError as exc:
        raise KeyError(f"{fact_id!r} is neither in the FactBase nor a declared proposed fact") from exc


class StateBodyTuning(BaseModel):
    """Harness parameters of the state body (design choices, not game facts)."""

    model_config = ConfigDict(frozen=True)

    grid_w: int = Field(default=32, ge=1, le=512)  # visible-surface ray grid
    grid_h: int = Field(default=18, ge=1, le=512)
    surface_max_dist: float = Field(default=64.0, gt=0)  # ray length cap (render distance caps it further)
    surface_budget: int = Field(default=512, ge=1)  # max visible blocks per snapshot
    surface_every_ticks: int = Field(default=2, ge=1)
    max_void_rays: int = Field(default=32, ge=0)
    snapshot_rate_hz: float = Field(default=20.0, gt=0, le=20)
    # camera slew (the 8:43 mirror client used 240 deg/s and 960 deg/s^2)
    max_deg_per_tick: float = Field(default=12.0, gt=0)
    max_accel_deg_per_tick2: float = Field(default=2.4, gt=0)
    look_tolerance_deg: float = Field(default=0.05, gt=0)
    # mineflayer's bot.look moves in whole steps of this size (vanilla 100% mouse sensitivity); a slew
    # settles within half a step, since a quantised camera cannot get closer to an arbitrary target.
    look_quantum_deg: float = Field(default=0.15, ge=0)
    look_max_ticks: int = Field(default=100, ge=1)
    # perception post-processing
    drop_scan_radius: float = Field(default=4.0, gt=0)  # report drops this close (horizontal blocks)
    track_gap_ticks: int = Field(default=10, ge=0)  # a detection keeps its track id across gaps this short
    eye_align_tolerance_deg: float = Field(default=0.5, gt=0)  # eye "aligned" when this close to the crosshair
    eye_trend_samples: int = Field(default=5, ge=2)  # height samples behind the rising / sinking verdict
    eye_vanish_ticks: int = Field(default=10, ge=1)  # an unseen eye with no outcome evidence becomes UNKNOWN
    eye_near_blocks: float = Field(default=3.0, gt=0)  # a dropped eye or shatter sound this close is the outcome
    pie_refresh_ticks: int = Field(default=20, ge=1)  # loaded ticking block entities are re-scanned this often
    freeze_watchdog_ticks: int = Field(default=40, ge=1)  # world age drift that voids a reported freeze
    request_timeout_s: float = Field(default=30.0, gt=0)
    connect_timeout_s: float = Field(default=10.0, gt=0)
    spawn_timeout_s: float = Field(default=60.0, gt=0)  # body.start() waits this long for the first world tick
    snapshot_stale_s: float = Field(default=1.0, gt=0)  # older snapshots are reported STALE
    snapshot_max_age_s: float = Field(default=5.0, gt=0)  # older still: UNAVAILABLE (never served as current)
