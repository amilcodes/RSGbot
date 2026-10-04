"""Wire protocol between the Python state body and the Node Mineflayer bridge (version 1).

JSON-RPC 2.0 over one WebSocket. Requests are the methods in :data:`METHODS`; the bridge pushes
``snapshot`` notifications after ``subscribe``. Every snapshot validates against
:class:`WireSnapshot` (``extra="forbid"``), so drift between ``bridge/mineflayer/lib/snapshot.mjs``
and this module fails loudly in tests (``tests/body_state/test_bridge_node.py`` checks the real
Node output).

Units on the wire are Mineflayer's: positions are world block coordinates (feet), angles are
radians with yaw 0 = north and counter-clockwise, pitch up-positive. They are converted to the F3
convention only in :mod:`rsg.bodies.state.convert` (``facing_from_mineflayer``).

Method notes (v1):

* ``set_controls {controls, buttons?: {attack, use}}`` holds the movement keys and, when
  ``buttons`` is given, presses / releases the mouse buttons (held open-ended until the next
  ``set_controls`` or ``release_all``; a held attack keeps breaking blocks, a held use repeats at
  the item-use cooldown unless an item is in use).
* ``attack`` / ``use {hold_ticks}`` hold a button for a fixed time with the same continuation.
* ``use`` follows the vanilla right-click precedence; the result's ``action`` is one of
  ``interact_entity``, ``interact_entity+use_item``, ``activate_block``, ``place``,
  ``use_on_block``, ``use_item``, ``none``.
* ``craft {item, count, all?}`` sends ``count`` single recipe requests (or one craft-all with
  ``all``); ``requests`` says how many, the crafted amount is read from the next screen.
* ``freeze {frozen, variant}`` is idempotent and reports a change only after the server confirmed
  it (ACTION_FAILED otherwise); ``status.freeze_lost`` says a watchdog dropped a freeze whose
  world age kept advancing. A session that ends while frozen has its freeze lifted.
* ``hello`` reports ``frozen`` (the server's state at connect) and ``freeze_supported``.

A line-of-sight (``los``) snapshot carries only what a player at the same client could perceive.
A ``full`` snapshot (teacher, validation) carries the same fields plus a separate ``privileged``
object; :class:`~rsg.bodies.state.client.StateBridgeClient` refuses any snapshot whose
``privileged`` field is set unless it holds a ``MINEFLAYER_STATE_FULL`` token.
"""

from enum import IntEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PROTOCOL_VERSION = 1

Vec = tuple[float, float, float]
IVec = tuple[int, int, int]


class RpcErrorCode(IntEnum):
    PARSE = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL = -32603
    NOT_READY = -32000
    NOT_CONFIGURED = -32001
    FORBIDDEN = -32002
    ACTION_FAILED = -32003
    BUSY = -32004


METHODS: frozenset[str] = frozenset(
    {
        "hello",
        "status",
        "subscribe",
        "unsubscribe",
        "snapshot",
        "look",
        "set_controls",
        "move",
        "attack",
        "use",
        "select_slot",
        "drop",
        "swap_offhand",
        "open_inventory",
        "close_screen",
        "window_click",
        "click_widget",
        "craft",
        "chord",
        "release_all",
        "wait_ticks",
        "freeze",
        "mirror_attach",
    }
)

CONTROL_NAMES: tuple[str, ...] = ("forward", "back", "left", "right", "jump", "sneak", "sprint")


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class WireSlot(_Wire):
    item: str  # namespaced item id
    count: int = Field(ge=1, le=64)
    damage: int | None = None
    variant: str | None = None


class WireEffect(_Wire):
    id: str  # "minecraft:fire_resistance"
    amplifier: int | None = None  # only on the inventory screen
    duration_ticks: int | None = None  # only on the inventory screen


class WirePlayer(_Wire):
    pos: Vec
    vel: Vec | None = None
    yaw: float  # Mineflayer radians
    pitch: float
    on_ground: bool | None = None
    eye_height: float
    sneaking: bool
    sprinting: bool
    health: float | None = None
    absorption: float | None = None
    food: int | None = None
    air_ticks: int | None = None
    armor: int | None = None
    xp_level: int | None = None
    selected_slot: int | None = Field(default=None, ge=0, le=8)
    on_fire: bool | None = None
    eye_in_lava: bool | None = None
    eye_in_water: bool | None = None
    vehicle: str | None = None
    effects: list[WireEffect] | None = None
    attack_ticks_since: int | None = None
    attack_speed: float | None = None
    dead: bool = False


ScreenWireType = Literal[
    "in_game", "inventory", "crafting_table", "furnace", "chest_small", "chest_large", "death", "pause_menu", "pause_f3esc", "unknown"
]


class WireScreen(_Wire):
    type: ScreenWireType
    title: str | None = None
    slots: dict[str, WireSlot | None] | None = None  # container slot id (string key) -> stack | empty
    cursor: WireSlot | None = None
    recipe_book_open: bool | None = None


class WireTarget(_Wire):
    pos: IVec
    name: str


class WireF3(_Wire):
    open: bool
    entities_rendered: int | None = None
    entities_loaded: int | None = None
    render_distance: int | None = None
    mob_counts: dict[str, int] | None = None
    spawn_chunks: int | None = None
    light_client: int | None = None
    light_sky: int | None = None
    light_block: int | None = None
    biome: str | None = None
    local_difficulty: float | None = None
    day: int | None = None
    targeted_block: WireTarget | None = None
    targeted_fluid: WireTarget | None = None


class WireEntity(_Wire):
    id: int
    name: str  # minecraft-data entity name: "zombie", "item", "eye_of_ender", "player" ...
    kind: str  # mineflayer entity type: mob | object | player | orb | global | other ...
    pos: Vec
    vel: Vec | None = None
    yaw: float | None = None
    pitch: float | None = None
    width: float
    height: float
    item: WireSlot | None = None  # for item entities
    tags: list[str] = Field(default_factory=list)
    visible_fraction: float = Field(ge=0.0, le=1.0)


class WireBlock(_Wire):
    pos: IVec
    name: str
    face: Literal["up", "down", "north", "south", "east", "west"] | None = None
    distance: float


class WireVoidRay(_Wire):
    dir: Vec
    distance: float


class WireSound(_Wire):
    name: str | None = None  # sound event, e.g. "entity.creeper.primed" (None when the id is unknown)
    sound_id: int | None = None
    category: str | None = None
    pos: Vec
    volume: float
    pitch: float
    age_ticks: int = Field(ge=0)


class WireChat(_Wire):
    text: str
    kind: Literal["chat", "system", "actionbar", "title"]
    translate: str | None = None
    args: list[str] = Field(default_factory=list)
    age_ticks: int = Field(ge=0)


class WireBossBar(_Wire):
    name: str
    fraction: float = Field(ge=0.0, le=1.0)
    color: str | int | None = None


class WireDeath(_Wire):
    dead: bool
    message: str | None = None
    translate: str | None = None
    args: list[str] = Field(default_factory=list)


class WirePieEntry(_Wire):
    name: str
    index: int


class WirePie(_Wire):
    open: bool
    path: list[str]
    entries: list[WirePieEntry]


class WireCamera(_Wire):
    fov_deg: float
    width: int
    height: int


class WireSnapshot(_Wire):
    v: int
    seq: int
    tick: int | None = None  # world age, interpolated between server time packets (orders snapshots)
    server_tick: int | None = None  # world age of the last server time packet: an exact sample
    frozen: bool
    mode: Literal["los", "full"]
    spawned: bool
    camera: WireCamera
    dimension: str | None = None
    player: WirePlayer | None = None
    hotbar: list[WireSlot | None] | None = None
    offhand: WireSlot | None = None
    screen: WireScreen | None = None
    f3: WireF3 | None = None
    entities: list[WireEntity] = Field(default_factory=list)
    blocks: list[WireBlock] = Field(default_factory=list)
    void_rays: list[WireVoidRay] = Field(default_factory=list)
    sounds: list[WireSound] = Field(default_factory=list)
    chat: list[WireChat] = Field(default_factory=list)
    bossbars: list[WireBossBar] = Field(default_factory=list)
    death: WireDeath | None = None
    pie: WirePie | None = None
    hitboxes: bool = False
    privileged: dict[str, Any] | None = None  # FULL snapshots only (teacher labels)


class HelloResult(_Wire):
    protocol: int
    bridge_version: str
    world: str  # "mineflayer" | "fake"
    game_version: str
    mineflayer_version: str | None = None
    mode: Literal["los", "full"]
    spawned: bool
    freeze_supported: bool
    frozen: bool = False  # the server is frozen right now (e.g. left frozen before this session)
    username: str | None = None


def session_config(
    *,
    fov_deg: float,
    width: int,
    height: int,
    f3_open: bool,
    entity_scaling: float,
    facts: Any = None,
    tuning: Any = None,
) -> dict[str, Any]:
    """The ``hello`` config block: camera intrinsics, LOS budget, render constants, windows, player
    geometry and timing, world bounds, freeze watchdog and pie refresh.

    Game numbers come from :func:`rsg.bodies.state.constants.fact_num` (FactBase first) or core
    constants; the bridge holds none of its own.
    """
    from rsg.core.units import DAY_LENGTH_TICKS, seconds_to_ticks

    from .constants import StateBodyTuning, fact_num

    t: StateBodyTuning = tuning or StateBodyTuning()
    return {
        "camera": {"fov_deg": float(fov_deg), "width": int(width), "height": int(height)},
        "los": {
            "grid_w": t.grid_w,
            "grid_h": t.grid_h,
            "max_dist": t.surface_max_dist,
            "budget": t.surface_budget,
            "surface_every_ticks": t.surface_every_ticks,
            "max_void_rays": t.max_void_rays,
        },
        "render": {
            "entity_base": fact_num(facts, "render.entity_base_distance"),
            "entity_scaling": float(entity_scaling),
            "block_entity_distance": fact_num(facts, "render.block_entity_distance"),
        },
        "f3": {
            "targeted_range": fact_num(facts, "f3.targeted_block_range"),
            "open": bool(f3_open),
            "day_ticks": DAY_LENGTH_TICKS,
        },
        "smoothing": {
            "max_deg_per_tick": t.max_deg_per_tick,
            "max_accel_deg_per_tick2": t.max_accel_deg_per_tick2,
            "tolerance_deg": t.look_tolerance_deg,
            "quantum_deg": t.look_quantum_deg,
            "max_ticks": t.look_max_ticks,
        },
        "windows": {
            "sound_ticks": seconds_to_ticks(fact_num(facts, "hud.subtitle_display_s")),
            "chat_ticks": seconds_to_ticks(fact_num(facts, "hud.chat_display_s")),
        },
        "player": {
            "eye_height": fact_num(facts, "player.eye_height"),
            "eye_height_sneaking": fact_num(facts, "player.eye_height_sneaking"),
            "block_reach": fact_num(facts, "player.block_reach"),
            "entity_reach": fact_num(facts, "player.entity_reach"),
            "use_repeat_ticks": int(fact_num(facts, "player.item_use_cooldown_ticks")),
            "dig_cooldown_ticks": int(fact_num(facts, "player.block_break_cooldown_ticks")),
        },
        "world": {
            "min_y": int(fact_num(facts, "world.min_y")),
            "max_y": int(fact_num(facts, "world.max_y")),
            "render_distance_min": int(fact_num(facts, "options.render_distance_min")),
            "render_distance_max": int(fact_num(facts, "options.render_distance_max")),
            "time_packet_ticks": int(fact_num(facts, "server.time_packet_interval_ticks")),
        },
        "freeze": {"watchdog_ticks": t.freeze_watchdog_ticks},
        "pie": {"refresh_ticks": t.pie_refresh_ticks},
    }
