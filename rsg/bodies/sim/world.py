"""SimWorld: the deterministic toy Minecraft 1.16.1 world behind SimBody.

Time advances only through :meth:`SimWorld.step` / :meth:`SimWorld.run` (the actuator
calls them for every world-time primitive), so the world is frozen between body calls and
while paused. One tick, in order:

1. player input and physics, vitals (hunger, regeneration, air, fire, lava, void,
   suffocation), effects, mining/use holds, portal timers, sleeping, item pickup;
2. scheduled fluid updates; block entities (furnaces smelt, spawners spawn);
3. entities within the active radius (mobs, projectiles, items, eyes, clouds, dragon);
   loaded-time aging of dropped items (despawn after the fact's 6,000 ticks);
4. natural spawning and despawning; day time advances.

Everything random comes from :class:`~rsg.bodies.sim.rng.SimRng` streams, so equal seeds
and equal action sequences give identical worlds.
"""

import math
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import FactBase
from rsg.core.observation import DeathCause
from rsg.core.units import DAY_LENGTH_TICKS, Dimension, convert_position

from .actions import PlayerActions
from .chunks import FALLING, META_EYE, META_HEAD, BlockEntity, DimStore
from .damage import DEATH_CAUSE, DEATH_KEYS, DamageKind, explode, hurt_player
from .dragon import Dragon, EndCrystal
from .entities import AreaCloud, Entity, EyeOfEnder, ItemEntity, Projectile
from .fluids import FluidSim
from .inventory import RecipeBook, SimStack, furnace_tick
from .mobs import Mob, barter_stack, make_mob
from .physics import AABB, BlockHit, has_collision, line_of_sight, move_entity
from .player import DeathRecord, PlayerState, SpawnPoint, UseState
from .registry import BlockRegistry, ItemRegistry
from .rng import SimRng, hash_ints
from .rules import SimRules, load_sim_facts
from .seedprofile import NetherPlanner, SeedProfile
from .structures import StructureIndex, StructureRecord
from .terrain import EndGen, NetherGen, OverworldGen

__all__ = ["ClientState", "SimConfig", "SimWorld", "SoundEvent", "ChatEvent", "TruthEvent"]


DEFAULT_ACTION_TICKS: dict[str, int] = {
    "look": 1,
    "aim_at_screen": 1,
    "select_slot": 1,
    "pick_block": 1,
    "drop": 1,
    "swap_offhand": 1,
    "open_inventory": 1,
    "close_screen": 1,
    "gui_click": 1,
    "click_widget": 1,
    "recipe_book_craft": 2,
    "press_chord": 1,
}


class SimConfig(BaseModel):
    """Knobs of one simulated world (not game facts; those are in SimRules)."""

    model_config = ConfigDict(extra="forbid")

    seed: int = 0
    render_distance: int = 10
    entity_distance_scaling: float = 5.0
    fov: float = 70.0
    window: tuple[int, int] = (1280, 720)
    gui_scale: int = 2
    natural_spawning: bool = True
    passive_mobs: bool = True
    idle_ticks_per_capture: int = Field(0, ge=0, le=20)
    look_noise_deg: float = Field(0.0, ge=0.0, le=5.0)
    action_ticks: dict[str, int] = Field(default_factory=lambda: dict(DEFAULT_ACTION_TICKS))
    report_effects: bool = False
    block_detect_radius: float = 32.0
    max_block_detections: int = 48
    hazard_radius: float = 24.0
    active_radius: float = 96.0
    fact_overrides: dict[str, Any] = Field(default_factory=dict)
    lang: dict[str, str] = Field(default_factory=dict)
    perception_dropout: dict[str, float] = Field(default_factory=dict)
    # Item ids whose icon the slot reader cannot name: their HUD and screen slots read UNKNOWN
    # (live 2026-10-07: granite outside the icon vocabulary, a worn wooden pickaxe). Off by default.
    unreadable_items: list[str] = Field(default_factory=list)
    # Ground truth on the shared run bus: OFF by default. Agent code must never subscribe to
    # ``sim.truth``; evaluators get truth through ``build_sim_body(truth_sink=...)``.
    publish_truth: bool = False
    # "pixel": detections carry only what a pixel detector could (noisy quantised distance,
    # size/occlusion confidence, no world-coordinate tags, line of sight for every class).
    # "oracle": exact distances, confidence 1 and ``pos:x,y,z`` block tags - for the
    # OracleDriver and hand-built test worlds only.
    perception_profile: Literal["pixel", "oracle"] = "pixel"
    # Subtitle arrow geometry (``sim.sound.arrow_model`` when None): "axes_30" (legacy: BOTH
    # within 30 degrees of the forward/backward axis) or "front_cone_60" (vanilla overlay as
    # recalled: NONE within 60 degrees of the look vector, one arrow otherwise).
    subtitle_arrow_model: Literal["axes_30", "front_cone_60"] | None = None
    # Perception latency: HUD health and subtitle lines reach the agent this many ticks late, drawn
    # per capture in [lo, hi] (pixel capture plus reading; real stacks lag a few ticks). Detections,
    # F3 and the rest are not delayed. None: no lag.
    perception_lag_ticks: tuple[int, int] | None = None
    # Vanilla walking inertia (opt-in): movement input accelerates a velocity that decays by the
    # ground (0.546 / tick) or air (0.91 / tick) friction, so a walk from rest covers ~0.83 blocks
    # in 5 ticks (not 1.08) and a released key glides ~0.26 blocks. Off: input speed is instant
    # (the legacy model every older test was written against). The gait bench and the stall
    # detector tests turn it on (micro-bench gait work, 2026-10-06).
    walk_inertia: bool = False


@dataclass
class ClientState:
    f3: bool = True
    hitboxes: bool = False
    chunk_borders: bool = False
    advanced_tooltips: bool = False
    pie: bool = False
    pie_path: tuple[str, ...] = ("root",)
    render_distance: int = 10
    fov: float = 70.0
    recipe_book_open: bool = False


@dataclass
class SoundEvent:
    tick: int
    key: str
    dim: Dimension
    pos: tuple[float, float, float] | None
    wall: int | None = None  # SimWorld.wall_ticks when played (subtitles age in wall-clock time)


@dataclass
class ChatEvent:
    tick: int
    key: str
    args: tuple[str, ...] = ()
    kind: str = "system"


@dataclass
class TruthEvent:
    tick: int
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class PortalRecord:
    dim: Dimension
    cells: tuple[tuple[int, int, int], ...]  # interior portal blocks
    axis: int

    @property
    def anchor(self) -> tuple[int, int, int]:
        return min(self.cells, key=lambda c: (c[1], c[0], c[2]))


class SimWorld(PlayerActions):
    """The simulated world. Construct directly or through a scenario."""

    def __init__(
        self,
        config: SimConfig | None = None,
        *,
        facts: FactBase | None = None,
        rules: SimRules | None = None,
        profile: SeedProfile | None = None,
        place_player: bool = True,
    ) -> None:
        self.config = config or SimConfig()
        self.seed = int(self.config.seed)
        self.rules = rules or SimRules(facts or load_sim_facts(), overrides=self.config.fact_overrides)
        self.blocks = BlockRegistry(self.rules)
        if self.blocks.AIR != 0:
            raise ValueError("minecraft:air must be block id 0")
        self.items = ItemRegistry(self.rules, self.blocks)
        self.recipes = RecipeBook(self.items, list(self.rules.table("recipes")))
        sm = self.rules.table("smelting")
        self.smelt_recipes: dict[str, str] = dict(sm["recipes"])
        self._fuel: dict[str, float] = {k: float(v) for k, v in sm["fuel"].items()}
        self.rng = SimRng(self.seed)
        self.profile = profile or SeedProfile.from_seed(self.seed, self.rules)
        self.ow_gen = OverworldGen(self.seed, self.rules, self.blocks)
        self.nether_gen = NetherGen(self.seed, self.rules, self.blocks)
        arr = self.profile.end_arrival
        self.end_gen = EndGen(self.seed, self.rules, self.blocks, {"kind": arr.kind, "gap": arr.gap, "depth": arr.depth})
        self.stores: dict[Dimension, DimStore] = {}
        self.structures = StructureIndex(self)
        self.nether_planner = NetherPlanner(self.seed, self.rules, self.nether_gen.biome_at)
        for dim, gen in ((Dimension.OVERWORLD, self.ow_gen), (Dimension.NETHER, self.nether_gen), (Dimension.END, self.end_gen)):
            st = DimStore(dim, gen, self.blocks)
            st.post_generate.append(self.structures.on_chunk)
            st.post_generate.append(self._populate_chunk)
            st.change_listeners.append(self._make_listener(dim))
            self.stores[dim] = st
        self.fluids = FluidSim(self)
        self.client = ClientState(render_distance=self.config.render_distance, fov=self.config.fov)
        self.tick = 0
        self.day_time = 0
        self.total_days = 0
        self.paused = False
        self.pause_variant: str | None = None
        self.entities: dict[int, Entity] = {}
        self._next_id = 1
        self._spatial: dict[tuple[Dimension, int, int], list[Entity]] = {}
        self.sounds: deque[SoundEvent] = deque(maxlen=int(self.rules.sound.get("max_sound_events", 256)))
        # perception lag (SimConfig.perception_lag_ticks): the lag of the capture being built, and the
        # player's health at the end of each recent tick
        self.perceived_lag = 0
        self.health_history: deque[tuple[int, float]] = deque(maxlen=64)
        # wall-clock time in ticks: advances with every game tick and also while paused
        # (pauses, paused captures, advance_wall), because subtitle entries age in real time
        self.wall_ticks = 0
        # callables run after every completed tick (scenario monitors, evaluators)
        self.tick_hooks: list[Callable[["SimWorld"], None]] = []
        # scenario monitors by name (ground truth for acceptance; e.g. "threat")
        self.monitors: dict[str, Any] = {}
        self.chat_log: list[ChatEvent] = []
        self.truth: list[TruthEvent] = []
        self.portals: list[PortalRecord] = []
        self.eye_throws: list[dict[str, Any]] = []
        self.dragon: Dragon | None = None
        self.dragon_killed = False
        self.end_initialised = False
        self.void_y = float(self.rules.player["void_below_y"])
        self.on_slept: list[Callable[[], None]] = []
        self._emitters: frozenset[int] | None = None
        self.igt_offset_ticks = 0
        self.scenario_name = "world"
        self.scenario_meta: dict[str, Any] = {}
        self.player = PlayerState(self)
        self.world_spawn: tuple[float, float, float] = (0.0, 0.0, 0.0)
        for s in self.profile.overworld:
            self.structures.register_overworld(s)
        for sh in self.profile.strongholds:
            self.structures.register_stronghold(sh)
        sx, sz = self.profile.world_spawn
        self.world_spawn = self._safe_surface(Dimension.OVERWORLD, sx, sz)
        if place_player:
            self.player.dim = Dimension.OVERWORLD
            self.player.x, self.player.y, self.player.z = self.world_spawn
            self.player.on_ground = True

    # ======================================================================================================
    # basic access
    # ======================================================================================================
    def store(self, dim: Dimension) -> DimStore:
        return self.stores[dim]

    def block_name(self, dim: Dimension, x: int, y: int, z: int) -> str:
        return self.blocks.name(self.store(dim).get(x, y, z))

    def fuel_value(self, item: str) -> float:
        if item in self._fuel:
            return self._fuel[item]
        for tag, members in self.items.tags.items():
            if item in members and f"#{tag}" in self._fuel:
                return self._fuel[f"#{tag}"]
        return 0.0

    def lava_contact_hp(self) -> float:
        return float(self.rules.lava_contact["hp_per_half_second"])

    def _make_listener(self, dim: Dimension) -> Callable[[int, int, int, int, int], None]:
        def on_change(x: int, y: int, z: int, old: int, new: int) -> None:
            self.fluids.on_change(dim, x, y, z)

        return on_change

    # ======================================================================================================
    # records, sounds, chat
    # ======================================================================================================
    def record(self, event_kind: str, /, **data: Any) -> None:
        self.truth.append(TruthEvent(self.tick, event_kind, data))

    def play_sound(self, key: str, dim: Dimension, pos: tuple[float, float, float] | None) -> None:
        self.sounds.append(SoundEvent(self.tick, key, dim, tuple(pos) if pos is not None else None, self.wall_ticks))

    def advance_wall(self, ticks: int) -> None:
        """Let wall-clock time pass without game time (an agent thinking while paused):
        subtitle entries keep ageing and expire after ``sim.sound.subtitle_ttl_ticks``."""
        self.wall_ticks += max(0, int(ticks))

    def chat(self, key: str, *args: str, kind: str = "system") -> None:
        self.chat_log.append(ChatEvent(self.tick, key, tuple(args), kind))

    def events(self, kind: str) -> list[TruthEvent]:
        return [e for e in self.truth if e.kind == kind]

    # ======================================================================================================
    # time and light
    # ======================================================================================================
    def is_day(self) -> bool:
        return self.day_time < int(self.rules.daycycle["dusk_start_tick"]) or self.day_time >= int(self.rules.daycycle["surface_spawn_end_tick"])

    def sky_light(self) -> int:
        dc = self.rules.daycycle
        t = self.day_time
        day, night = int(dc["day_sky_light"]), int(dc["night_sky_light"])
        a, b, c = int(dc["dusk_start_tick"]), int(dc["night_start_tick"]), int(dc["dawn_start_tick"])
        if t < a:
            return day
        if t < b:
            return round(day - (day - night) * (t - a) / (b - a))
        if t < c:
            return night
        return round(night + (day - night) * (t - c) / (DAY_LENGTH_TICKS - c))

    def light_at(self, dim: Dimension, x: float, y: float, z: float) -> int:
        """Combined light: max(sky light where the column is open (Overworld), block light)."""
        sky, block = self.light_parts(dim, x, y, z)
        return max(sky, block)

    def light_parts(self, dim: Dimension, x: float, y: float, z: float) -> tuple[int, int]:
        """(sky light, block light) at a point: sky light where the column is open in the
        Overworld, block light from light-emitting blocks within 7 (taxicab) blocks."""
        st = self.store(dim)
        bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
        sky = 0
        if dim is Dimension.OVERWORLD and st.sky_exposed(bx, by, bz):
            sky = self.sky_light()
        return sky, self.block_light_at(dim, x, y, z)

    def block_light_at(self, dim: Dimension, x: float, y: float, z: float) -> int:
        """Block light from light-emitting blocks within 7 (taxicab) blocks."""
        st = self.store(dim)
        bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
        if self._emitters is None:
            self._emitters = frozenset(d.id for d in self.blocks.defs if d.light > 0)
        found = st.find_blocks(self._emitters, range((bx - 7) >> 4, ((bx + 7) >> 4) + 1), range((bz - 7) >> 4, ((bz + 7) >> 4) + 1), by - 7, by + 7, generate=False)
        block = 0
        if len(found):
            light = self.blocks.defs
            for fx, fy, fz in found:
                d = abs(int(fx) - bx) + abs(int(fy) - by) + abs(int(fz) - bz)
                if d <= 7:
                    block = max(block, light[st.get(int(fx), int(fy), int(fz))].light - d)
        return max(0, block)

    # ======================================================================================================
    # entities
    # ======================================================================================================
    def spawn(self, e: Entity) -> Entity:
        e.id = self._next_id
        self._next_id += 1
        self.entities[e.id] = e
        self._spatial.setdefault((e.dim, math.floor(e.x) >> 4, math.floor(e.z) >> 4), []).append(e)
        return e

    def spawn_mob(self, kind: str, dim: Dimension, pos: tuple[float, float, float], *, reason: str = "scenario", **kw: Any) -> Mob:
        home = kw.pop("home", None)
        m = make_mob(self, kind, dim, pos, **kw)
        if home is not None and hasattr(m, "home"):
            m.home = home
        self.spawn(m)
        self.record("mob_spawned", mob=kind, id=m.id, reason=reason, dim=dim.value)
        return m

    def spawn_structure_entity(self, rec: StructureRecord, kind: str, pos: tuple[float, float, float], kw: dict[str, Any]) -> Entity | None:
        return self.spawn_mob(kind, rec.dim, pos, reason=f"structure:{rec.kind}", **kw)

    def entities_near(self, dim: Dimension, pos: tuple[float, float, float], radius: float) -> list[Entity]:
        out: list[Entity] = []
        cx0, cx1 = math.floor(pos[0] - radius) >> 4, math.floor(pos[0] + radius) >> 4
        cz0, cz1 = math.floor(pos[2] - radius) >> 4, math.floor(pos[2] + radius) >> 4
        r2 = radius * radius
        for cx in range(cx0, cx1 + 1):
            for cz in range(cz0, cz1 + 1):
                for e in self._spatial.get((dim, cx, cz), ()):
                    if not e.removed and (e.x - pos[0]) ** 2 + (e.y - pos[1]) ** 2 + (e.z - pos[2]) ** 2 <= r2:
                        out.append(e)
        return out

    def mobs(self, kind: str | None = None, dim: Dimension | None = None) -> list[Mob]:
        return [e for e in self.entities.values() if isinstance(e, Mob) and not e.removed and (kind is None or e.kind == kind) and (dim is None or e.dim is dim)]

    def _rebuild_spatial(self) -> None:
        sp: dict[tuple[Dimension, int, int], list[Entity]] = {}
        dead = []
        for e in self.entities.values():
            if e.removed:
                dead.append(e.id)
                continue
            sp.setdefault((e.dim, math.floor(e.x) >> 4, math.floor(e.z) >> 4), []).append(e)
        for i in dead:
            del self.entities[i]
        self._spatial = sp

    def is_loaded(self, dim: Dimension, x: float, z: float) -> bool:
        p = self.player
        if dim is Dimension.OVERWORLD:
            sx, _, sz = self.world_spawn
            r = float(self.rules.spawning["spawn_chunk_radius_blocks"])
            if abs(x - sx) <= r and abs(z - sz) <= r:
                return True
        if p.dim is not dim:
            return False
        r = self.client.render_distance * 16
        return abs(x - p.x) <= r and abs(z - p.z) <= r

    # ======================================================================================================
    # stepping
    # ======================================================================================================
    def step(self) -> None:
        """Advance the world one game tick (no-op while paused)."""
        if self.paused:
            return
        self._rebuild_spatial()
        self.player_tick()
        self.fluids.tick()
        self._tick_block_entities()
        self._tick_entities()
        if self.tick % int(self.rules.spawning["attempt_interval_ticks"]) == 0:
            self._spawn_cycle()
        self.tick += 1
        self.wall_ticks += 1
        if self.config.perception_lag_ticks is not None:
            self.health_history.append((self.tick, self.player.health))
        self.day_time += 1
        if self.day_time >= DAY_LENGTH_TICKS:
            self.day_time -= DAY_LENGTH_TICKS
            self.total_days += 1
        for hook in list(self.tick_hooks):
            hook(self)

    def run(self, ticks: int, *, stop_on_death: bool = True) -> int:
        """Advance up to ``ticks`` ticks. Stops early when the player dies (if asked)."""
        n = 0
        for _ in range(max(0, int(ticks))):
            if self.paused:
                break
            was_alive = self.player.alive
            self.step()
            n += 1
            if stop_on_death and was_alive and not self.player.alive:
                break
        return n

    def fast_forward(self, ticks: int) -> None:
        """Advance the clocks without simulating (scenario set-up only)."""
        self.tick += ticks
        self.wall_ticks += ticks
        self.day_time = (self.day_time + ticks) % DAY_LENGTH_TICKS

    def _tick_entities(self) -> None:
        p = self.player
        ar = self.config.active_radius
        ar2 = ar * ar
        for e in list(self.entities.values()):
            if e.removed:
                continue
            active = e.dim is p.dim and ((e.x - p.x) ** 2 + (e.z - p.z) ** 2 <= ar2)
            if isinstance(e, Dragon):
                active = p.dim is Dimension.END
            if active:
                e.tick(self)
            if isinstance(e, ItemEntity) and not e.removed and self.is_loaded(e.dim, e.x, e.z):
                e.age_loaded(self)
            if not e.removed and isinstance(e, Mob):
                self._maybe_despawn(e)

    def _maybe_despawn(self, m: Mob) -> None:
        if m.persistent or m.category != "monster":
            return
        p = self.player
        mm = self.rules.mob_motion
        if m.dim is not p.dim:
            return
        d = math.hypot(m.x - p.x, m.z - p.z)
        if d > float(mm["despawn_far"]):
            m.remove(self)
        elif d > float(mm["despawn_random_beyond"]) and self.rng.stream("spawning").random() < float(mm["despawn_random_chance"]):
            m.remove(self)

    # -- block entities ---------------------------------------------------------------------------------------------------
    def _tick_block_entities(self) -> None:
        p = self.player
        st = self.store(p.dim)
        for be in list(st.block_entities.values()):
            if not self.is_loaded(p.dim, be.pos[0], be.pos[2]):
                continue
            if be.kind == "furnace":
                if furnace_tick(be.data, self.smelt_recipes, self.fuel_value, self.rules.smelt_ticks, self.items.stack_size):
                    self.record("smelted", pos=be.pos)
            elif be.kind == "spawner":
                self._tick_spawner(p.dim, be)

    def _tick_spawner(self, dim: Dimension, be: BlockEntity) -> None:
        p = self.player
        x, y, z = be.pos
        if not p.alive or math.dist((p.x, p.y, p.z), (x + 0.5, y + 0.5, z + 0.5)) > self.rules.num("spawner.activation_radius"):
            return
        mob = be.data.get("mob")
        if mob not in ("blaze", "silverfish", "zombie", "skeleton", "spider", "cave_spider"):
            return
        mob = "spider" if mob == "cave_spider" else mob
        be.data["delay"] = int(be.data.get("delay", 20)) - 1
        if be.data["delay"] > 0:
            return
        cyc = self.rules.spawner_cycle
        rng = self.rng.stream("spawner")
        be.data["delay"] = rng.randint(cyc["min"], cyc["max"])
        nearby = sum(1 for e in self.entities_near(dim, (x + 0.5, y + 0.5, z + 0.5), 8.0) if isinstance(e, Mob) and e.kind == mob)
        if nearby >= cyc["nearby_cap"]:
            return
        st = self.store(dim)
        spawned = 0
        for _ in range(cyc["max_spawns"] * 3):
            if spawned >= cyc["max_spawns"]:
                break
            r = float(self.rules.table("fortress")["blaze_spawn_radius"]) if mob == "blaze" else 4.0
            sx, sy, sz = x + rng.uniform(-r, r), y + rng.randint(-1, 1), z + rng.uniform(-r, r)
            m = make_mob(self, mob, dim, (math.floor(sx) + 0.5, float(math.floor(sy)), math.floor(sz) + 0.5))
            if has_collision(st, m.box()):
                continue
            if mob != "blaze" and not self.blocks.SOLID[st.get(math.floor(sx), math.floor(sy) - 1, math.floor(sz))]:
                continue
            self.spawn(m)
            self.record("mob_spawned", mob=mob, id=m.id, reason="spawner", dim=dim.value)
            spawned += 1

    # -- natural spawning --------------------------------------------------------------------------------------------------
    def _spawn_cycle(self) -> None:
        if not self.config.natural_spawning:
            return
        p = self.player
        if not p.alive:
            return
        cfg = self.rules.spawning
        dimkey = {Dimension.OVERWORLD: "overworld", Dimension.NETHER: "nether", Dimension.END: "end"}[p.dim]
        rng = self.rng.stream("spawning")
        if rng.random() >= float(cfg["chance"][dimkey]):
            return
        count = sum(1 for e in self.entities_near(p.dim, p.pos, 128.0) if isinstance(e, Mob) and e.category == "monster" and not e.persistent)
        if count >= int(cfg["caps"][dimkey]):
            return
        ang = rng.random() * 2 * math.pi
        dist = rng.uniform(float(cfg["min_distance"]), float(cfg["max_distance"]))
        x, z = p.x + math.cos(ang) * dist, p.z + math.sin(ang) * dist
        st = self.store(p.dim)
        bx, bz = math.floor(x), math.floor(z)
        if p.dim is Dimension.OVERWORLD:
            biome = "overworld"
        elif p.dim is Dimension.NETHER:
            biome = self.nether_gen.biome_at(x, z)
        else:
            biome = "end"
        weights = cfg["weights"].get(biome, {})
        if not weights:
            return
        vr = int(cfg["vertical_range"])
        y0 = math.floor(p.y)
        for dy in range(-vr, vr + 1):
            y = y0 + (dy // 2 if dy % 2 == 0 else -(dy // 2 + 1))
            below = st.get(bx, y - 1, bz)
            if not self.blocks.SOLID[below] or self.blocks.FLUID[below] or self.blocks.defs[below].magma or below == self.blocks.id("minecraft:bedrock"):
                continue
            if st.get(bx, y, bz) != 0 or st.get(bx, y + 1, bz) != 0:
                continue
            if p.dim is Dimension.OVERWORLD:
                exposed = st.sky_exposed(bx, y, bz)
                if exposed and self.is_day():
                    return
                if exposed and self.day_time < self.rules.first_outdoor_spawn_tick:
                    return
                if self.light_at(p.dim, bx + 0.5, y + 0.5, bz + 0.5) > int(self.rules.daycycle["max_spawn_light"]) and not exposed:
                    return
            names = sorted(weights)
            tot = sum(float(weights[n]) for n in names)
            u = rng.random() * tot
            acc = 0.0
            kind = names[-1]
            for n in names:
                acc += float(weights[n])
                if u < acc:
                    kind = n
                    break
            m = make_mob(self, kind, p.dim, (bx + 0.5, float(y), bz + 0.5))
            if kind == "ghast":
                m.y = float(y + 4)
            if has_collision(st, m.box()):
                return
            self.spawn(m)
            self.record("mob_spawned", mob=kind, id=m.id, reason="natural", dim=p.dim.value, pos=(m.x, m.y, m.z), biome=biome)
            return

    def _populate_chunk(self, store: DimStore, chunk: Any) -> None:
        if store.dim is not Dimension.OVERWORLD or not self.config.passive_mobs:
            return
        rng = random.Random(hash_ints(self.seed, "passive", chunk.cx, chunk.cz))
        cfg = self.rules.spawning
        if rng.random() >= float(cfg["passive_groups_per_chunk"]):
            return
        weights = cfg["passive_weights"]
        names = sorted(weights)
        u = rng.random() * sum(float(weights[n]) for n in names)
        acc, kind = 0.0, names[-1]
        for n in names:
            acc += float(weights[n])
            if u < acc:
                kind = n
                break
        lx, lz = rng.randint(2, 13), rng.randint(2, 13)
        hm = chunk.heightmap[lz * 16 + lx]
        top = int(chunk.np_blocks[hm, lz, lx]) if hm >= 0 else 0
        if hm < 0 or top != self.blocks.id("minecraft:grass_block"):
            return
        for k in range(rng.randint(2, 4)):
            pos = (chunk.cx * 16 + lx + 0.5 + k * 0.6, float(hm + 1), chunk.cz * 16 + lz + 0.5)
            self.spawn_mob(kind, Dimension.OVERWORLD, pos, reason="chunk_population", persistent=True)

    # ======================================================================================================
    # blocks
    # ======================================================================================================
    def remove_block(self, dim: Dimension, x: int, y: int, z: int, *, drop_chance: float = 1.0, cause: str = "break", by_player: bool = False, harvest: bool = True) -> int:
        """Remove a block with its side effects. Returns the previous block id."""
        st = self.store(dim)
        b, m = st.get_full(x, y, z)
        if b == 0:
            return 0
        d = self.blocks.defs[b]
        rng = self.rng.stream("loot")
        drops: list[SimStack] = []
        if d.bed:
            head = self._bed_other_half(dim, x, y, z, m)
            if head is not None:
                st.set(head[0], head[1], head[2], 0)
            st.remove_entity(x, y, z)
            if head is not None:
                st.remove_entity(*head)
            drops.append(SimStack("minecraft:white_bed", 1))
        elif harvest and rng.random() < drop_chance:
            drops += self._block_drops(d, rng)
        be = st.remove_entity(x, y, z)
        if be is not None:
            if be.kind == "chest":
                drops += [s for s in be.data.get("slots", []) if s]
            elif be.kind == "furnace":
                drops += [be.data[k] for k in ("input", "fuel", "output") if be.data.get(k)]
        st.set(x, y, z, 0)
        angers = d.angers_piglins
        if d.name == "minecraft:nether_gold_ore":
            angers = self.rules.value("nether_gold_ore.mining_angers_piglins") is True
        if angers and by_player:
            self.anger_piglins(dim, (x + 0.5, y + 0.5, z + 0.5), self.rules.num("piglin.gold_anger_radius"), reason=f"broke {d.name}")
        if d.name == "minecraft:obsidian":
            self._break_portals_near(dim, x, y, z)
        for s in drops:
            if s.count > 0:
                self.drop_item(dim, (x + 0.5, y + 0.4, z + 0.5), s, pickup_delay=10, scatter=True)
        self._gravity_update(dim, x, y + 1, z)
        self.record("block_removed", dim=dim.value, pos=(x, y, z), block=d.name, cause=cause, by_player=by_player, drops=[(s.item, s.count) for s in drops])
        return b

    def _block_drops(self, d: Any, rng: random.Random) -> list[SimStack]:
        out: list[SimStack] = []
        if d.drop_special == "gravel_flint":
            if rng.random() < self.rules.num("gravel.flint_chance"):
                return [SimStack("minecraft:flint", 1)]
            return [SimStack("minecraft:gravel", 1)]
        drop = d.drop
        if drop is None:
            pass
        elif isinstance(drop, str):
            out.append(SimStack(drop, 1))
        else:
            n = rng.randint(int(drop[1]), int(drop[2]))
            if n > 0:
                out.append(SimStack(str(drop[0]), n))
        if d.drop_chance is not None and rng.random() < d.drop_chance[1]:
            out.append(SimStack(d.drop_chance[0], 1))
        return out

    def _bed_other_half(self, dim: Dimension, x: int, y: int, z: int, meta: int) -> tuple[int, int, int] | None:
        facing = meta & 3
        dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[facing]
        if meta & META_HEAD:
            ox, oz = x - dx, z - dz
        else:
            ox, oz = x + dx, z + dz
        st = self.store(dim)
        if self.blocks.defs[st.get(ox, y, oz)].bed:
            return (ox, y, oz)
        return None

    def bed_parts(self, dim: Dimension, x: int, y: int, z: int) -> tuple[tuple[int, int, int], tuple[int, int, int]] | None:
        """(foot, head) of the bed containing (x, y, z)."""
        st = self.store(dim)
        b, m = st.get_full(x, y, z)
        if not self.blocks.defs[b].bed:
            return None
        other = self._bed_other_half(dim, x, y, z, m)
        if other is None:
            return ((x, y, z), (x, y, z))
        return ((other, (x, y, z)) if m & META_HEAD else ((x, y, z), other))

    def _gravity_update(self, dim: Dimension, x: int, y: int, z: int) -> None:
        st = self.store(dim)
        while True:
            b = st.get(x, y, z)
            if not self.blocks.defs[b].gravity:
                return
            yy = y - 1
            while yy > 0 and (st.get(x, yy, z) == 0 or self.blocks.FLUID[st.get(x, yy, z)] or self.blocks.REPLACEABLE[st.get(x, yy, z)]):
                yy -= 1
            st.set(x, y, z, 0)
            st.set(x, yy + 1, z, b)
            self.record("block_fell", dim=dim.value, block=self.blocks.name(b), from_y=y, to_y=yy + 1, x=x, z=z)
            y += 1

    def anger_piglins(self, dim: Dimension, center: tuple[float, float, float], radius: float, *, reason: str, need_los: bool = False) -> int:
        from .mobs import Piglin

        n = 0
        st = self.store(dim)
        for e in self.entities_near(dim, center, radius):
            if isinstance(e, Piglin) and not e.baby:
                if need_los and not line_of_sight(st, e.eye(), center):
                    continue
                e.anger(self, reason)
                n += 1
        return n

    def nearest_hoglin_repellent(self, dim: Dimension, pos: tuple[float, float, float], radius: float) -> tuple[float, float, float] | None:
        st = self.store(dim)
        ids = self.blocks.ids("minecraft:warped_fungus", "minecraft:nether_portal")
        r = int(math.ceil(radius))
        found = st.find_blocks(ids, range((math.floor(pos[0]) - r) >> 4, ((math.floor(pos[0]) + r) >> 4) + 1), range((math.floor(pos[2]) - r) >> 4, ((math.floor(pos[2]) + r) >> 4) + 1), math.floor(pos[1]) - 4, math.floor(pos[1]) + 4, generate=False)
        best = None
        bd = math.inf
        for x, y, z in found:
            d = math.dist((x + 0.5, y + 0.5, z + 0.5), pos)
            if d <= radius and d < bd:
                best, bd = (x + 0.5, y + 0.5, z + 0.5), d
        return best

    def on_fluid_entered(self, dim: Dimension, x: int, y: int, z: int, kind: int) -> None:
        if kind == self.blocks.LAVA:
            for e in self.entities_near(dim, (x + 0.5, y + 0.5, z + 0.5), 1.0):
                if isinstance(e, ItemEntity) and math.floor(e.x) == x and math.floor(e.z) == z:
                    e.tick(self)

    # ======================================================================================================
    # items, projectiles, explosions
    # ======================================================================================================
    def drop_item(self, dim: Dimension, pos: tuple[float, float, float], stack: SimStack, *, pickup_delay: int = 10, vel: tuple[float, float, float] | None = None, scatter: bool = False) -> ItemEntity:
        e = ItemEntity(dim, pos[0], pos[1], pos[2], stack, pickup_delay)
        if vel is not None:
            e.vx, e.vy, e.vz = vel
        elif scatter:
            r = self.rng.stream("loot")
            e.vx, e.vy, e.vz = r.uniform(-0.1, 0.1), 0.2, r.uniform(-0.1, 0.1)
        self.spawn(e)
        return e

    def throw_item(self, dim: Dimension, origin: tuple[float, float, float], stack: SimStack, dir_xz: tuple[float, float], reach: float) -> ItemEntity:
        """Throw an item so that it lands about ``reach`` blocks away horizontally."""
        speed = max(0.05, reach * 0.06)
        return self.drop_item(dim, origin, stack, pickup_delay=10, vel=(dir_xz[0] * speed, 0.25, dir_xz[1] * speed))

    def barter_draw(self) -> SimStack:
        rng = self.rng.stream("barter")
        entries = self.rules.barter_entries
        total = sum(w for _, w, _, _ in entries)
        u = rng.randrange(total)
        acc = 0
        for name, w, lo, hi in entries:
            acc += w
            if u < acc:
                return barter_stack(name, rng.randint(lo, hi))
        name, _, lo, hi = entries[-1]
        return barter_stack(name, lo)

    def explode(self, dim: Dimension, center: tuple[float, float, float], power: float, *, source: str, fire: bool = False, destroy_blocks: bool = True, exclude_entity: int | None = None) -> dict[str, Any]:
        return explode(self, dim, center, power, source=source, fire=fire, destroy_blocks=destroy_blocks, exclude_entity=exclude_entity)

    def shoot_at_player(self, mob: Mob, kind: str, *, speed: float, damage: float, inaccuracy_deg: float, gravity: float) -> Projectile:
        p = self.player
        sx, sy, sz = mob.eye()
        tx, ty, tz = p.center()
        dx, dy, dz = tx - sx, ty - sy, tz - sz
        dist = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
        if gravity > 0:
            dy += dist * gravity * 2.0  # aim above for the drop
        rng = self.rng.stream("combat")
        yaw = math.atan2(dz, dx) + math.radians(rng.gauss(0.0, inaccuracy_deg))
        hd = math.hypot(dx, dz)
        pitch = math.atan2(dy, hd) + math.radians(rng.gauss(0.0, inaccuracy_deg))
        vx = math.cos(yaw) * math.cos(pitch) * speed
        vz = math.sin(yaw) * math.cos(pitch) * speed
        vy = math.sin(pitch) * speed
        proj = Projectile(kind, mob.dim, sx, sy, sz, vx, vy, vz, owner=mob.id, gravity=gravity, drag=0.99 if gravity > 0 else 1.0, damage=damage)
        self.spawn(proj)
        return proj

    def projectile_hit_entity(self, proj: Projectile, target: Any) -> None:
        from .dragon import Dragon as _Dragon
        from .mobs import Blaze, Enderman

        kind = proj.kind
        is_player = target is self.player
        src = (proj.x - proj.vx, proj.y - proj.vy, proj.z - proj.vz)
        if kind == "ghast_fireball":
            if is_player:
                hurt_player(self, proj.damage, DamageKind.PROJECTILE, source_pos=src, source="ghast_fireball", already_scaled=True)
            elif hasattr(target, "hurt"):
                deflected = proj.owner == "player" and getattr(target, "kind", "") == "ghast"
                target.hurt(self, float(self.rules.combat["ghast_player_fireball_damage"]) if deflected else proj.damage, DamageKind.PROJECTILE, by_player=proj.owner == "player", source_pos=src)
            proj.remove(self)
            self.explode(proj.dim, (proj.x, proj.y, proj.z), self.rules.explosion_powers["ghast_fireball"], source="ghast_fireball", fire=True)
            return
        if kind == "ender_pearl":
            proj.remove(self)
            self._pearl_land(proj)
            return
        if kind == "splash_potion":
            proj.remove(self)
            self._splash(proj)
            return
        if is_player:
            if kind == "small_fireball":
                lost = hurt_player(self, proj.damage, DamageKind.PROJECTILE, source_pos=src, source="small_fireball", already_scaled=True)
                blocked = lost == 0 and self.player.shield_ready(self)
                if not blocked:
                    self.player.fire_ticks = max(self.player.fire_ticks, int(self.rules.projectiles["small_fireball"]["ignite_ticks"]))
            elif kind == "arrow":
                hurt_player(self, proj.damage, DamageKind.PROJECTILE, source_pos=src, source="arrow")
            proj.remove(self)
            return
        by_player = proj.owner == "player"
        if isinstance(target, EndCrystal):
            target.destroy(self, by_player=by_player, cause=kind)
            proj.remove(self)
            return
        if isinstance(target, Enderman) and kind in ("arrow", "snowball", "ender_pearl"):
            target.teleport_near(self, target.x, target.y, target.z, 4.0, float(self.rules.mob_motion["enderman_teleport_range"]))
            proj.remove(self)
            return
        if isinstance(target, _Dragon):
            if kind == "arrow":
                hb = target.head_box()
                head = math.dist((proj.x, proj.y, proj.z), hb.center) < 1.5
                target.hurt_part(self, proj.damage or self._arrow_damage(proj), DamageKind.PROJECTILE, head=head, by_player=by_player)
            proj.remove(self)
            return
        if kind == "snowball":
            dmg = float(self.rules.projectiles["snowball"]["blaze_damage"]) if isinstance(target, Blaze) else 0.0
            if isinstance(target, Blaze) and by_player and self.rules.value("blaze.snowball_kill_drops_rod") is not True:
                pass
            if dmg > 0 and hasattr(target, "hurt"):
                target.hurt(self, dmg, DamageKind.PROJECTILE, by_player=by_player and self.rules.value("blaze.snowball_kill_drops_rod") is True, source_pos=src)
            proj.remove(self)
            return
        if kind == "small_fireball" and getattr(target, "fire_immune", False):
            proj.remove(self)  # fire-immune mobs (blazes, ghasts ...) ignore small fireballs
            return
        if hasattr(target, "hurt"):
            dmg = proj.damage if proj.owner != "player" else self._arrow_damage(proj)
            target.hurt(self, dmg, DamageKind.PROJECTILE, by_player=by_player, source_pos=src)
        proj.remove(self)

    def _arrow_damage(self, proj: Projectile) -> float:
        base = float(self.rules.projectiles["arrow"]["base_damage"])
        speed = math.sqrt(proj.vx ** 2 + proj.vy ** 2 + proj.vz ** 2)
        dmg = math.ceil(speed * base)
        if proj.data.get("crit"):
            dmg += self.rng.stream("combat").randint(0, dmg // 2 + 1)
        return float(dmg)

    def projectile_hit_block(self, proj: Projectile, hit: BlockHit) -> None:
        kind = proj.kind
        if kind == "ghast_fireball":
            proj.remove(self)
            self.explode(proj.dim, (proj.x, proj.y, proj.z), self.rules.explosion_powers["ghast_fireball"], source="ghast_fireball", fire=True)
            return
        if kind == "ender_pearl":
            proj.remove(self)
            self._pearl_land(proj, hit)
            return
        if kind == "splash_potion":
            proj.remove(self)
            self._splash(proj)
            return
        if kind == "arrow" and proj.owner == "player":
            fx, fy, fz = hit.face
            self.drop_item(proj.dim, (hit.x + 0.5 + fx * 0.7, hit.y + 0.5 + fy * 0.7, hit.z + 0.5 + fz * 0.7), SimStack("minecraft:arrow", 1), pickup_delay=10)
        proj.remove(self)

    def _pearl_land(self, proj: Projectile, hit: BlockHit | None = None) -> None:
        p = self.player
        if proj.owner != "player" or not p.alive or p.dim is not proj.dim:
            return
        x, y, z = proj.x, proj.y, proj.z
        if hit is not None:
            fx, fy, fz = hit.face
            x, y, z = hit.x + 0.5 + fx, hit.y + (1.0 if fy > 0 else 0.0) + (fy if fy < 0 else 0), hit.z + 0.5 + fz
        p.x, p.y, p.z = x, y, z
        p.vx = p.vy = p.vz = 0.0
        p.wvx = p.wvz = 0.0
        p.fall_distance = 0.0
        self.record("pearl_teleport", pos=(round(x, 2), round(y, 2), round(z, 2)))
        hurt_player(self, float(self.rules.projectiles["ender_pearl"]["fall_damage"]), DamageKind.PEARL, source="ender_pearl", blockable=False)

    def _splash(self, proj: Projectile) -> None:
        p = self.player
        r = float(self.rules.effects["splash_radius"])
        if p.alive and p.dim is proj.dim and math.dist(p.center(), (proj.x, proj.y, proj.z)) <= r:
            variant = proj.data.get("variant")
            if variant in ("fire_resistance", "long_fire_resistance"):
                ticks = int(self.rules.effects["long_fire_resistance_ticks" if variant.startswith("long") else "fire_resistance_ticks"])
                p.add_effect("fire_resistance", ticks)
                self.record("effect_applied", effect="fire_resistance", ticks=ticks, by="splash")

    def finish_eye(self, eye: EyeOfEnder) -> None:
        for rec in self.eye_throws:
            if rec["throw_id"] == eye.throw_id:
                rec["outcome"] = eye.outcome
                rec["end_tick"] = self.tick
                rec["end_pos"] = (eye.x, eye.y, eye.z)
        self.record("eye_finished", throw_id=eye.throw_id, outcome=eye.outcome, rising=eye.rising)

    # ======================================================================================================
    # death and respawn
    # ======================================================================================================
    def kill_player(self, kind: DamageKind, *, source: str | None = None) -> None:
        p = self.player
        if not p.alive:
            return
        p.alive = False
        p.health = 0.0
        cause = DEATH_CAUSE.get(kind, DeathCause.UNKNOWN)
        if kind is DamageKind.MELEE and source == "ender_dragon":
            cause = DeathCause.DRAGON
        st = self.store(p.dim)
        feet = st.get(math.floor(p.x), math.floor(p.y + 0.1), math.floor(p.z))
        in_lava = feet == self.blocks.LAVA or kind is DamageKind.LAVA
        stacks = p.inventory.clear()
        if p.window is not None:
            p.window = None
        lost = False
        if cause is DeathCause.VOID or p.y < self.void_y:
            lost = True
        elif in_lava and self.rules.value("lava.destroys_items") is True:
            lost = True
        if not lost:
            for s in stacks:
                self.drop_item(p.dim, (p.x, p.y + 0.5, p.z), s, pickup_delay=10, scatter=True)
        key = DEATH_KEYS.get(kind, "death.attack.generic")
        rec = DeathRecord(self.tick, p.dim, (p.x, p.y, p.z), cause, key, source, sum(s.count for s in stacks), lost)
        p.death = rec
        p.deaths.append(rec)
        p.screen_special = "death"
        p.use = UseState("none")
        p.use_held = p.attack_held = False
        p.sleeping = 0
        self.chat(key, "Player", source or "", kind="chat")
        self.record("player_died", cause=cause.value, kind=kind.value, source=source, dim=p.dim.value, pos=(round(p.x, 2), round(p.y, 2), round(p.z, 2)), items=rec.items_dropped, items_lost=lost)
        from .mobs import ZombifiedPiglin

        for m in self.mobs():
            if isinstance(m, ZombifiedPiglin):
                m.angry_ticks = 0
                m.aggro = False

    def respawn(self) -> None:
        p = self.player
        if p.alive:
            return
        dest: tuple[Dimension, tuple[float, float, float]] | None = None
        sp = p.spawn
        if sp is not None:
            st = self.store(sp.dim)
            if self.blocks.defs[st.get(*sp.bed)].bed:
                spot = self._bed_respawn_spot(sp.dim, sp.bed)
                if spot is not None:
                    dest = (sp.dim, spot)
            if dest is None:
                self.chat("block.minecraft.spawn.not_valid")
                p.spawn = None
        if dest is None:
            dest = (Dimension.OVERWORLD, self._safe_surface(Dimension.OVERWORLD, self.world_spawn[0], self.world_spawn[2]))
        old_dim = p.dim
        p.dim, (p.x, p.y, p.z) = dest[0], dest[1]
        p.vx = p.vy = p.vz = 0.0
        p.wvx = p.wvz = 0.0
        p.alive = True
        p.health = p.max_health
        p.absorption = 0.0
        p.hunger = int(self.rules.hunger["max_hunger"])
        p.saturation = float(self.rules.hunger["start_saturation"])
        p.exhaustion = 0.0
        p.air = int(self.rules.player["max_air_ticks"])
        p.fire_ticks = 0
        p.effects.clear()
        p.fall_distance = 0.0
        p.on_ground = True
        p.screen_special = None
        p.portal_ticks = 0
        p.ticks_since_rest = 0
        self.record("player_respawned", dim=p.dim.value, pos=(round(p.x, 2), round(p.y, 2), round(p.z, 2)), from_dim=old_dim.value, at_bed=sp is not None and p.spawn is not None)

    def _bed_respawn_spot(self, dim: Dimension, bed: tuple[int, int, int]) -> tuple[float, float, float] | None:
        st = self.store(dim)
        bx, by, bz = bed
        for dy in (0, -1, 1):
            for dx in (-1, 1, 0, -2, 2):
                for dz in (0, -1, 1, -2, 2):
                    x, y, z = bx + dx, by + dy, bz + dz
                    if self.blocks.SOLID[st.get(x, y - 1, z)] and not self.blocks.SOLID[st.get(x, y, z)] and not self.blocks.SOLID[st.get(x, y + 1, z)] and not self.blocks.FLUID[st.get(x, y, z)]:
                        if self.blocks.defs[st.get(x, y - 1, z)].bed:
                            continue
                        return (x + 0.5, float(y), z + 0.5)
        return None

    def _safe_surface(self, dim: Dimension, x: float, z: float) -> tuple[float, float, float]:
        st = self.store(dim)
        for r in range(0, 24):
            for dx in range(-r, r + 1):
                for dz in (-r, r) if abs(dx) != r else range(-r, r + 1):
                    bx, bz = math.floor(x) + dx, math.floor(z) + dz
                    y = st.surface_y(bx, bz)
                    below = st.get(bx, y - 1, bz)
                    if y > 0 and not self.blocks.FLUID[below] and not self.blocks.FLUID[st.get(bx, y, bz)] and below not in self.blocks.ids("minecraft:oak_leaves", "minecraft:birch_leaves", "minecraft:spruce_leaves"):
                        return (bx + 0.5, float(y), bz + 0.5)
        return (math.floor(x) + 0.5, float(st.surface_y(math.floor(x), math.floor(z))), math.floor(z) + 0.5)

    # ======================================================================================================
    # portals and dimensions
    # ======================================================================================================
    def try_light_portal(self, dim: Dimension, x: int, y: int, z: int) -> PortalRecord | None:
        """If (x, y, z) is the interior of a valid obsidian frame, fill it with portal blocks."""
        if dim is Dimension.END:
            return None
        st = self.store(dim)
        OBS = self.blocks.id("minecraft:obsidian")
        inner = {0, self.blocks.FIRE}
        pcfg = self.rules.table("portal")
        wmin, hmin = (int(v) for v in pcfg["frame_min"])
        wmax, hmax = (int(v) for v in pcfg["frame_max"])
        for axis, (ax, az) in ((0, (1, 0)), (1, (0, 1))):
            by = y
            while by > y - hmax and st.get(x, by - 1, z) in inner:
                by -= 1
            if st.get(x, by - 1, z) != OBS:
                continue
            lx, lz = x, z
            n = 0
            while n < wmax and st.get(lx - ax, by, lz - az) in inner:
                lx, lz = lx - ax, lz - az
                n += 1
            if st.get(lx - ax, by, lz - az) != OBS:
                continue
            w = 0
            while w <= wmax and st.get(lx + ax * w, by, lz + az * w) in inner and st.get(lx + ax * w, by - 1, lz + az * w) == OBS:
                w += 1
            if w < wmin or w > wmax or st.get(lx + ax * w, by, lz + az * w) != OBS:
                continue
            h = 0
            while h <= hmax and st.get(lx - ax, by + h, lz - az) == OBS and st.get(lx + ax * w, by + h, lz + az * w) == OBS and all(st.get(lx + ax * i, by + h, lz + az * i) in inner for i in range(w)):
                h += 1
            if h < hmin or h > hmax:
                continue
            if not all(st.get(lx + ax * i, by + h, lz + az * i) == OBS for i in range(w)):
                continue
            cells = tuple((lx + ax * i, by + j, lz + az * i) for i in range(w) for j in range(h))
            NP = self.blocks.id("minecraft:nether_portal")
            for c in cells:
                st.set(c[0], c[1], c[2], NP, axis)
            rec = PortalRecord(dim, cells, axis)
            self.portals.append(rec)
            self.play_sound("subtitles.block.portal.ambient", dim, (x + 0.5, y + 0.5, z + 0.5))
            self.record("portal_lit", dim=dim.value, anchor=rec.anchor, width=w, height=h)
            return rec
        return None

    def _break_portals_near(self, dim: Dimension, x: int, y: int, z: int) -> None:
        st = self.store(dim)
        NP = self.blocks.id("minecraft:nether_portal")
        for rec in list(self.portals):
            if rec.dim is not dim:
                continue
            if any(abs(c[0] - x) + abs(c[1] - y) + abs(c[2] - z) == 1 for c in rec.cells):
                for c in rec.cells:
                    if st.get(*c) == NP:
                        st.set(c[0], c[1], c[2], 0)
                self.portals.remove(rec)
                self.record("portal_broken", dim=dim.value, anchor=rec.anchor)

    def _find_portal(self, dim: Dimension, x: float, z: float, radius: float) -> PortalRecord | None:
        best, bd = None, math.inf
        NP = self.blocks.id("minecraft:nether_portal")
        for rec in self.portals:
            if rec.dim is not dim:
                continue
            ax, ay, az = rec.anchor
            if self.store(dim).get(ax, ay, az) != NP:
                continue
            d = max(abs(ax + 0.5 - x), abs(az + 0.5 - z))
            if d <= radius and d < bd:
                best, bd = rec, d
        return best

    def _build_portal_at(self, dim: Dimension, x: int, y: int, z: int) -> PortalRecord:
        st = self.store(dim)
        OBS = self.blocks.id("minecraft:obsidian")
        for dx in range(-1, 3):
            for dz in range(-2, 3):
                st.set(x + dx, y - 1, z + dz, OBS)
                for dy in range(0, 4):
                    st.set(x + dx, y + dy, z + dz, 0)
        for i in range(-1, 3):
            st.set(x + i, y - 1, z, OBS)
            st.set(x + i, y + 3, z, OBS)
        for j in range(-1, 4):
            st.set(x - 1, y + j, z, OBS)
            st.set(x + 2, y + j, z, OBS)
        rec = self.try_light_portal(dim, x, y, z)
        assert rec is not None
        self.record("portal_generated", dim=dim.value, anchor=rec.anchor)
        return rec

    def _portal_site(self, dim: Dimension, x: float, y: float, z: float) -> tuple[int, int, int]:
        st = self.store(dim)
        bx, bz = math.floor(x), math.floor(z)
        if dim is Dimension.NETHER:
            sea = self.nether_gen.lava_sea
            for r in range(0, 17):
                for dx in range(-r, r + 1):
                    for dz in (-r, r) if abs(dx) != r else range(-r, r + 1):
                        cx, cz = bx + dx, bz + dz
                        f = self.nether_gen.floor_at(cx, cz)
                        c = self.nether_gen.ceiling_at(cx, cz)
                        if f - 1 >= sea and c - f >= 6:
                            ok = all(self.blocks.SOLID[st.get(cx + i, f - 1, cz)] for i in range(-1, 3))
                            if ok:
                                return (cx, f, cz)
            yy = int(min(max(y, sea + 3), 100))
            return (bx, yy, bz)
        sy = st.surface_y(bx, bz)
        return (bx, max(sy, 1), bz)

    def travel_nether_portal(self) -> None:
        p = self.player
        src = p.dim
        if src is Dimension.END:
            return
        dst = Dimension.NETHER if src is Dimension.OVERWORLD else Dimension.OVERWORLD
        tgt = convert_position(_v3(p.x, p.y, p.z), src, dst)
        radius = self.rules.num("portal.nether_side_link_radius") if dst is Dimension.NETHER else float(self.rules.table("portal")["overworld_link_radius"])
        rec = self._find_portal(dst, tgt.x, tgt.z, radius)
        created = False
        if rec is None:
            site = self._portal_site(dst, tgt.x, tgt.y, tgt.z)
            rec = self._build_portal_at(dst, *site)
            created = True
        ax, ay, az = rec.anchor
        p.dim = dst
        p.x, p.y, p.z = ax + 0.5, float(ay), az + 0.5
        p.vx = p.vy = p.vz = 0.0
        p.wvx = p.wvz = 0.0
        p.fall_distance = 0.0
        p.portal_ticks = 0
        p.portal_lock = True
        if p.window is not None:
            p.window = None
        self.record("dimension_change", src=src.value, dst=dst.value, via="nether_portal", pos=(p.x, p.y, p.z), created_portal=created)

    def enter_end(self) -> None:
        p = self.player
        st = self.store(Dimension.END)
        if not self.end_initialised:
            self._init_end()
        (px, py, pz), facing = self.rules.end_platform
        fx, fy, fz = math.floor(px), math.floor(py) - 1, math.floor(pz)
        OBS = self.blocks.id("minecraft:obsidian")
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                st.set(fx + dx, fy, fz + dz, OBS)
                for dy in (1, 2, 3):
                    st.set(fx + dx, fy + dy, fz + dz, 0)
        p.dim = Dimension.END
        p.x, p.y, p.z = px, py, pz
        p.yaw = {"south": 0.0, "west": 90.0, "north": 180.0, "east": -90.0}[facing]
        p.pitch = 0.0
        p.vx = p.vy = p.vz = 0.0
        p.wvx = p.wvz = 0.0
        p.fall_distance = 0.0
        p.on_ground = True
        if p.window is not None:
            p.window = None
        if self.dragon is None and not self.dragon_killed:
            self.dragon = Dragon(self, self.end_gen.fountain)
            self.spawn(self.dragon)
            self.record("dragon_spawned")
        self.record("dimension_change", src=Dimension.OVERWORLD.value, dst=Dimension.END.value, via="end_portal", arrival=self.profile.end_arrival.kind)

    def _init_end(self) -> None:
        self.end_initialised = True
        for i, pil in enumerate(self.end_gen.pillars):
            self.spawn(EndCrystal(Dimension.END, pil["x"] + 0.5, float(pil["top"] + 1), pil["z"] + 0.5, caged=pil["caged"], pillar=i))
        rng = random.Random(hash_ints(self.seed, "end.endermen"))
        st = self.store(Dimension.END)
        n = 0
        for _ in range(self.profile.end_endermen * 4):
            if n >= self.profile.end_endermen:
                break
            ang, r = rng.random() * 2 * math.pi, rng.uniform(20, 90)
            x, z = math.cos(ang) * r, math.sin(ang) * r
            y = st.surface_y(math.floor(x), math.floor(z))
            if y <= 0:
                continue
            self.spawn_mob("enderman", Dimension.END, (math.floor(x) + 0.5, float(y), math.floor(z) + 0.5), reason="end_population")
            n += 1

    def on_dragon_dead(self, dragon: Dragon) -> None:
        self.dragon_killed = True
        self.dragon = None
        st = self.store(Dimension.END)
        fx, fy, fz = self.end_gen.fountain
        rim = float(self.rules.table("worldgen.end")["fountain"]["rim_radius"])
        EP = self.blocks.id("minecraft:end_portal")
        for dx in range(-3, 4):
            for dz in range(-3, 4):
                d = math.hypot(dx, dz)
                if 0 < d <= rim - 0.5:
                    st.set(fx + dx, fy, fz + dz, EP)
        st.set(fx, fy + 4, fz, self.blocks.id("minecraft:dragon_egg"))
        self.record("dragon_killed")
        self.play_sound("subtitles.block.end_portal.spawn", Dimension.END, (fx + 0.5, fy + 0.5, fz + 0.5))

    def roll_credits(self) -> None:
        p = self.player
        p.credits_seen = True
        p.screen_special = "credits"
        self.record("credits")

    def find_frame_portal(self, dim: Dimension, x: int, y: int, z: int) -> tuple[int, int, int] | None:
        """Centre (cx, y, cz) of the 3x3 end-portal interior whose frame ring contains (x, y, z)."""
        st = self.store(dim)
        F = self.blocks.id("minecraft:end_portal_frame")
        for cx in range(x - 2, x + 3):
            for cz in range(z - 2, z + 3):
                ring = _frame_ring(cx, cz)
                if (x, z) in ring and all(st.get(fx, y, fz) == F for fx, fz in ring):
                    return (cx, y, cz)
        return None

    def frames_filled(self, dim: Dimension, center: tuple[int, int, int]) -> int:
        st = self.store(dim)
        cx, y, cz = center
        return sum(1 for fx, fz in _frame_ring(cx, cz) if st.get_meta(fx, y, fz) & META_EYE)

    def activate_end_portal(self, dim: Dimension, center: tuple[int, int, int]) -> None:
        st = self.store(dim)
        cx, y, cz = center
        EP = self.blocks.id("minecraft:end_portal")
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                st.set(cx + dx, y, cz + dz, EP)
        self.play_sound("subtitles.block.end_portal.spawn", dim, (cx + 0.5, y + 0.5, cz + 0.5))
        self.record("end_portal_activated", center=center)

    # ======================================================================================================
    # player tick
    # ======================================================================================================
    def player_tick(self) -> None:
        p = self.player
        if not p.alive:
            return
        r = self.rules
        pc = r.player
        if p.hurt_time > 0:
            p.hurt_time -= 1
        p.ticks_since_rest += 1
        p.since_swing += 1
        if p.place_cd > 0:
            p.place_cd -= 1
        # effects
        for name, (t, amp) in list(p.effects.items()):
            t -= 1
            if name == "regeneration" and t % int(r.effects["regeneration_2_interval_ticks"]) == 0 and p.health < p.max_health:
                p.health = min(p.max_health, p.health + 1)
            if name == "wither" and t % int(r.effects["wither_interval_ticks"]) == 0:
                hurt_player(self, 1.0, DamageKind.WITHER, source="wither", blockable=False)
            if t <= 0:
                del p.effects[name]
                if name == "absorption":
                    p.absorption = 0.0
            else:
                p.effects[name] = (t, amp)
        if not p.alive:
            return
        if p.sleeping > 0:
            self._sleep_tick()
            return
        if p.screen_special in ("death", "credits"):
            return
        self._move_player()
        if not p.alive:
            return
        self._environment()
        if not p.alive:
            return
        self._hunger_tick()
        self.actions_tick()
        self._portal_tick()
        self._pickup()

    def _move_player(self) -> None:
        p = self.player
        r = self.rules
        pc = r.player
        st = self.store(p.dim)
        keys = p.keys
        gui = p.window is not None
        fwd = 0 if gui else (int(keys.forward) - int(keys.back))
        strafe = 0 if gui else (int(keys.left) - int(keys.right))
        p.sneaking = bool(keys.sneak) and not gui
        using = p.use.kind in ("eat", "drink", "bow", "shield")
        p.sprinting = bool(keys.sprint) and fwd > 0 and p.hunger >= int(pc["sprint_min_hunger"]) and not p.sneaking and not using
        in_water, in_lava, eye_water = self._fluid_state()
        speed = float(pc["sprint_speed_bps"] if p.sprinting else (pc["sneak_speed_bps"] if p.sneaking else pc["walk_speed_bps"])) / r.tps
        if using:
            speed *= float(pc["use_item_speed_factor"])
        if in_water:
            speed *= float(pc["water_speed_factor"])
        if in_lava:
            speed *= float(pc["lava_speed_factor"])
        mx = mz = 0.0
        if fwd or strafe:
            yr = math.radians(p.yaw)
            fx, fz = -math.sin(yr), math.cos(yr)
            lx, lz = math.cos(yr), math.sin(yr)
            mx = fx * fwd + lx * strafe
            mz = fz * fwd + lz * strafe
            n = math.hypot(mx, mz)
            mx, mz = mx / n * speed, mz / n * speed
        jump = bool(keys.jump) and not gui
        if jump:
            if (in_water or in_lava) and not p.on_ground:
                p.vy = min(p.vy + float(pc["swim_up_velocity"]), 0.12)
            elif p.on_ground:
                p.vy = float(pc["jump_velocity"])
                p.on_ground = False
                p.add_exhaustion(float(r.hunger["sprint_jump" if p.sprinting else "jump"]))
            elif in_water or in_lava:
                p.vy = float(pc["swim_up_velocity"]) * 2
        if self.config.walk_inertia:
            # vanilla: velocity += input * accel; move; velocity *= friction. Steady state equals the
            # declared speed: accel = speed * (1 - f_ground) on the ground, speed * (1 - f_air) aloft.
            fg, fa = 0.546, 0.91
            k = (1.0 - fg) if p.on_ground else (1.0 - fa)
            p.wvx += mx * k
            p.wvz += mz * k
            mx, mz = p.wvx, p.wvz
        dx, dz = mx + p.vx, mz + p.vz
        dy = p.vy
        if p.on_ground and dy == 0.0 and not (in_water or in_lava):
            dy = -float(pc["gravity"]) * float(pc["vertical_drag"])  # vanilla re-probes the ground every tick
        res = move_entity(st, p.box(), dx, dy, dz, on_ground=p.on_ground, step_height=float(pc["step_height"]), sneak_guard=float(pc["sneak_edge_drop"]) if p.sneaking else None)
        ox, oz = p.x, p.z
        p.x += res.dx
        p.y += res.dy
        p.z += res.dz
        moved = math.hypot(p.x - ox, p.z - oz)
        if p.sprinting and p.on_ground:
            p.add_exhaustion(moved * float(r.hunger["sprint_per_block"]))
        elif in_water:
            p.add_exhaustion(moved * float(r.hunger["swim_per_block"]))
        landed = res.on_ground and not p.on_ground
        if res.dy < 0 and not in_water:
            p.fall_distance -= res.dy
        if in_lava:
            p.fall_distance *= 0.5
        if in_water:
            p.fall_distance = 0.0
        p.on_ground = res.on_ground
        if res.on_ground:
            if p.fall_distance > 0:
                self._land(p.fall_distance)
            p.fall_distance = 0.0
            p.vy = 0.0
        else:
            if res.hit_ceiling:
                p.vy = 0.0
            if in_water or in_lava:
                p.vy = p.vy * float(pc["fluid_vertical_drag"]) - float(pc["fluid_sink_velocity"])
            else:
                p.vy = (p.vy - float(pc["gravity"])) * float(pc["vertical_drag"])
        if self.config.walk_inertia:
            if abs(res.dx - dx) > 1e-9:
                p.wvx = 0.0  # a collision stops the walk velocity on that axis
            if abs(res.dz - dz) > 1e-9:
                p.wvz = 0.0
            fw = 0.546 if p.on_ground else 0.91
            p.wvx *= fw
            p.wvz *= fw
            if abs(p.wvx) < 1e-4:
                p.wvx = 0.0
            if abs(p.wvz) < 1e-4:
                p.wvz = 0.0
        f = 0.6 if p.on_ground else 0.91
        p.vx *= f
        p.vz *= f
        if abs(p.vx) < 1e-4:
            p.vx = 0.0
        if abs(p.vz) < 1e-4:
            p.vz = 0.0

    def _land(self, distance: float) -> None:
        p = self.player
        st = self.store(p.dim)
        below = st.get(math.floor(p.x), math.floor(p.y - 0.01), math.floor(p.z))
        d = self.blocks.defs[below]
        if d.fluid == "water":
            return
        if p.mounted is not None and self.rules.boat_cancels_fall(distance):
            # boat.fall_immunity_exceptions is untested: under the harsh policy the boat
            # never cancels fall damage (rules.boat_cancels_fall is False) until validated
            return
        dmg = self.rules.fall_damage(distance, d.fall_factor)
        if dmg > 0:
            hurt_player(self, dmg, DamageKind.FALL, source="fall", blockable=False)

    def _fluid_state(self) -> tuple[bool, bool, bool]:
        p = self.player
        st = self.store(p.dim)
        reg = self.blocks
        bx, bz = math.floor(p.x), math.floor(p.z)
        feet = st.get(bx, math.floor(p.y + 0.1), bz)
        body = st.get(bx, math.floor(p.y + 1.0), bz)
        eye = st.get(bx, math.floor(p.eye()[1]), bz)
        in_water = reg.FLUID[feet] == "water" or reg.FLUID[body] == "water"
        in_lava = reg.FLUID[feet] == "lava" or reg.FLUID[body] == "lava"
        return in_water, in_lava, reg.FLUID[eye] == "water"

    def _environment(self) -> None:
        p = self.player
        r = self.rules
        pc = r.player
        st = self.store(p.dim)
        reg = self.blocks
        in_water, in_lava, eye_water = self._fluid_state()
        bx, bz = math.floor(p.x), math.floor(p.z)
        # lava / fire contact
        if in_lava:
            hurt_player(self, self.lava_contact_hp(), DamageKind.LAVA, source="lava", blockable=False)
            p.fire_ticks = int(pc["lava_fire_ticks"])
        else:
            feet = st.get(bx, math.floor(p.y + 0.1), bz)
            if feet == reg.FIRE:
                hurt_player(self, float(pc["fire_contact_damage"]), DamageKind.FIRE, source="fire", blockable=False)
                p.fire_ticks = max(p.fire_ticks, int(pc["fire_block_ticks"]))
        if not p.alive:
            return
        below = st.get(bx, math.floor(p.y - 0.01), bz)
        if p.on_ground and reg.defs[below].magma and not p.sneaking:
            hurt_player(self, float(pc["magma_damage"]), DamageKind.MAGMA, source="magma", blockable=False)
        if in_water and p.fire_ticks > 0:
            p.fire_ticks = 0
        if p.fire_ticks > 0 and not in_lava:
            p.fire_ticks -= 1
            if p.fire_ticks % int(pc["burn_interval_ticks"]) == 0:
                hurt_player(self, float(pc["burn_damage"]), DamageKind.ON_FIRE, source="burning", blockable=False)
        if not p.alive:
            return
        # air
        if eye_water:
            p.air -= 1
            if p.air <= -int(pc["drown_interval_ticks"]):
                p.air = 0
                hurt_player(self, float(pc["drown_damage"]), DamageKind.DROWN, source="water", blockable=False)
        else:
            p.air = min(int(pc["max_air_ticks"]), max(p.air, 0) + int(pc["air_refill_per_tick"]))
        if not p.alive:
            return
        # suffocation
        ex, ey, ez = p.eye()
        eb = st.get(math.floor(ex), math.floor(ey), math.floor(ez))
        if reg.SOLID[eb] and reg.OPAQUE[eb] and reg.HEIGHT[eb] >= 1.0:
            hurt_player(self, float(pc["suffocation_damage"]), DamageKind.SUFFOCATION, source="in_wall", blockable=False)
        # void
        if p.y < self.void_y and self.tick % 10 == 0:
            hurt_player(self, float(pc["void_damage"]), DamageKind.VOID, source="void", blockable=False)

    def _hunger_tick(self) -> None:
        p = self.player
        h = self.rules.hunger
        per = float(h["exhaustion_per_point"])
        while p.exhaustion >= per:
            p.exhaustion -= per
            if p.saturation > 0:
                p.saturation = max(0.0, p.saturation - 1.0)
            else:
                p.hunger = max(0, p.hunger - 1)
        p.food_timer += 1
        regen_min = int(self.rules.num("food.regen_min_hunger"))
        mx = int(h["max_hunger"])
        if p.hunger >= mx and p.saturation > 0 and p.health < p.max_health:
            if p.food_timer >= int(h["fast_regen_interval_ticks"]):
                p.food_timer = 0
                amt = min(p.saturation, float(h["regen_exhaustion"])) / float(h["regen_exhaustion"])
                p.health = min(p.max_health, p.health + amt)
                p.add_exhaustion(min(p.saturation, float(h["regen_exhaustion"])))
        elif p.hunger >= regen_min and p.health < p.max_health:
            if p.food_timer >= int(h["slow_regen_interval_ticks"]):
                p.food_timer = 0
                p.health = min(p.max_health, p.health + 1.0)
                p.add_exhaustion(float(h["regen_exhaustion"]))
        elif p.hunger <= 0:
            if p.food_timer >= int(h["starve_interval_ticks"]):
                p.food_timer = 0
                floor = self.rules.num("easy.starvation_floor_hp")
                if p.health > floor:
                    hurt_player(self, min(float(h["starve_damage"]), p.health - floor), DamageKind.STARVE, source="starve", blockable=False)
        else:
            p.food_timer = 0

    def _portal_tick(self) -> None:
        p = self.player
        st = self.store(p.dim)
        box = p.box()
        NP = self.blocks.id("minecraft:nether_portal")
        EP = self.blocks.id("minecraft:end_portal")
        in_np = in_ep = False
        for x in range(math.floor(box.minx), math.floor(box.maxx - 1e-7) + 1):
            for y in range(math.floor(box.miny), math.floor(box.maxy - 1e-7) + 1):
                for z in range(math.floor(box.minz), math.floor(box.maxz - 1e-7) + 1):
                    b = st.get(x, y, z)
                    if b == NP:
                        in_np = True
                    elif b == EP:
                        in_ep = True
        if in_ep:
            if p.dim is Dimension.END:
                self.roll_credits()
            elif p.dim is Dimension.OVERWORLD:
                self.enter_end()
            return
        if in_np:
            if p.portal_lock:
                return
            p.portal_ticks += 1
            if p.portal_ticks >= int(self.rules.player["portal_wait_ticks"]):
                self.travel_nether_portal()
        else:
            p.portal_ticks = 0
            p.portal_lock = False

    def _pickup(self) -> None:
        p = self.player
        reach = float(self.rules.player["pickup_reach"])
        box = p.box().inflate(reach, 0.5, reach)
        for e in self.entities_near(p.dim, p.center(), 3.0):
            if isinstance(e, ItemEntity) and not e.removed and e.pickup_delay <= 0 and box.intersects(e.box()):
                before = e.stack.count
                left = p.inventory.add(e.stack)
                if left < before:
                    self.play_sound("subtitles.entity.item.pickup", p.dim, p.pos)
                    self.record("item_picked_up", item=e.stack.item, variant=e.stack.variant, count=before - left)
                if left <= 0:
                    e.remove(self)
                else:
                    e.stack.count = left

    def _sleep_tick(self) -> None:
        p = self.player
        p.sleeping += 1
        hb, vb = self.rules.refusal_box
        if self._monster_near_bed(p.x, p.y, p.z, hb, vb):
            p.sleeping = 0
            self.chat("block.minecraft.bed.not_safe")
            return
        if p.sleeping >= self.rules.sleep_ticks:
            p.sleeping = 0
            if self.day_time >= self.rules.sleep_window_start:
                self.day_time = 0
                self.total_days += 1
                p.ticks_since_rest = 0
                self.record("slept", tick=self.tick)
                for fn in self.on_slept:
                    fn()

    def _monster_near_bed(self, x: float, y: float, z: float, hbox: float, vbox: float) -> bool:
        """1.16.1 Monster.isPreventingPlayerRest: every Monster blocks sleep (calm endermen
        and piglins included) except a zombified piglin that is not angry at the player;
        ghasts and hoglins are not Monster subclasses (``prevents_rest: false``)."""
        from .mobs import ZombifiedPiglin

        for m in self.entities_near(self.player.dim, (x, y, z), hbox + vbox + 2):
            if not isinstance(m, Mob) or m.removed or m.category != "monster":
                continue
            if not bool(m.stats.get("prevents_rest", True)):
                continue
            if isinstance(m, ZombifiedPiglin) and not m.aggro:
                continue
            if abs(m.x - x) <= hbox and abs(m.z - z) <= hbox and abs(m.y - y) <= vbox:
                return True
        return False


def _frame_ring(cx: int, cz: int) -> list[tuple[int, int]]:
    return [(cx + i, cz - 2) for i in (-1, 0, 1)] + [(cx + i, cz + 2) for i in (-1, 0, 1)] + [(cx - 2, cz + i) for i in (-1, 0, 1)] + [(cx + 2, cz + i) for i in (-1, 0, 1)]


def _v3(x: float, y: float, z: float) -> Any:
    from rsg.core.units import Vec3

    return Vec3(x, y, z)
