"""The simulated player: position, view, vitals, effects, inventory and input state."""

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from rsg.core.body import KeyState
from rsg.core.observation import DeathCause
from rsg.core.units import Dimension

from .inventory import PlayerInventory, SimStack, Window
from .physics import AABB

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["DeathRecord", "PlayerState", "SpawnPoint"]


@dataclass
class SpawnPoint:
    dim: Dimension
    bed: tuple[int, int, int]  # foot block of the bed
    set_tick: int
    confirmed_by_message: bool = True


@dataclass
class DeathRecord:
    tick: int
    dim: Dimension
    pos: tuple[float, float, float]
    cause: DeathCause
    key: str
    source: str | None
    items_dropped: int
    items_lost: bool


@dataclass
class UseState:
    """What a held right-click is doing."""

    kind: str  # "eat" | "drink" | "bow" | "shield" | "sleep_wait" | "none"
    ticks: int = 0
    item: str | None = None


class PlayerState:
    def __init__(self, world: "SimWorld") -> None:
        r = world.rules
        pc = r.player
        self.width = float(pc["width"])
        self.height = float(pc["height"])
        self.eye_height = float(pc["eye_height"])
        self.sneak_eye_height = float(pc["sneak_eye_height"])
        self.max_health = float(pc["max_health"])
        self.dim = Dimension.OVERWORLD
        self.x = self.y = self.z = 0.0
        self.vx = self.vy = self.vz = 0.0
        self.wvx = self.wvz = 0.0  # walking velocity (SimConfig.walk_inertia)
        self.yaw = 0.0
        self.pitch = 0.0
        self.on_ground = False
        self.fall_distance = 0.0
        self.sneaking = False
        self.sprinting = False
        self.health = self.max_health
        self.absorption = 0.0
        self.hunger = int(r.hunger["max_hunger"])
        self.saturation = float(r.hunger["start_saturation"])
        self.exhaustion = 0.0
        self.food_timer = 0
        self.air = int(pc["max_air_ticks"])
        self.fire_ticks = 0
        self.hurt_time = 0
        self.last_hurt = 0.0
        self.effects: dict[str, tuple[int, int]] = {}
        self.inventory = PlayerInventory(world.items)
        self.alive = True
        self.death: DeathRecord | None = None
        self.deaths: list[DeathRecord] = []
        self.spawn: SpawnPoint | None = None
        self.keys = KeyState()
        self.use_held = False
        self.attack_held = False
        self.melee_this_press = False
        self.attack_cooldown = 0  # vanilla MinecraftClient.attackCooldown: 10000 while a screen is open
        self.use = UseState("none")
        self.place_cd = 0
        self.mining: tuple[int, int, int] | None = None
        self.mining_progress = 0.0
        self.break_cooldown = 0  # vanilla 1.16 ClientPlayerInteractionManager.blockBreakingCooldown: 5 after a held break
        self.since_swing = 100
        self.portal_ticks = 0
        self.portal_lock = False
        self.sleeping = 0
        self.mounted: int | None = None
        self.window: Window | None = None
        self.screen_special: str | None = None  # "death" | "credits" | "pause_menu" | "pause_f3esc"
        self.shield_ticks = 0
        self.damage_log: list[tuple[int, str, float, str | None]] = []
        self.ticks_since_rest = 0
        self.credits_seen = False

    # -- geometry ----------------------------------------------------------------------------------------------
    @property
    def pos(self) -> tuple[float, float, float]:
        return (self.x, self.y, self.z)

    def box(self) -> AABB:
        return AABB.of_entity(self.x, self.y, self.z, self.width, self.height)

    def eye(self) -> tuple[float, float, float]:
        return (self.x, self.y + (self.sneak_eye_height if self.sneaking else self.eye_height), self.z)

    def center(self) -> tuple[float, float, float]:
        return (self.x, self.y + self.height / 2.0, self.z)

    def look_vec(self) -> tuple[float, float, float]:
        y, p = math.radians(self.yaw), math.radians(self.pitch)
        return (-math.sin(y) * math.cos(p), -math.sin(p), math.cos(y) * math.cos(p))

    def facing_vec_horizontal(self) -> tuple[float, float]:
        y = math.radians(self.yaw)
        return (-math.sin(y), math.cos(y))

    # -- effects -----------------------------------------------------------------------------------------------
    def has_effect(self, name: str) -> bool:
        e = self.effects.get(name)
        return e is not None and e[0] > 0

    def add_effect(self, name: str, ticks: int, amplifier: int = 0) -> None:
        cur = self.effects.get(name)
        if cur is None or cur[0] < ticks or cur[1] < amplifier:
            self.effects[name] = (max(ticks, cur[0] if cur else 0), max(amplifier, cur[1] if cur else 0))

    def add_exhaustion(self, amount: float) -> None:
        self.exhaustion += amount

    # -- shield ---------------------------------------------------------------------------------------------------
    def holding_shield(self) -> bool:
        off = self.inventory.offhand
        held = self.inventory.held
        return (off is not None and off.item == "minecraft:shield") or (held is not None and held.item == "minecraft:shield")

    def shield_ready(self, world: "SimWorld") -> bool:
        return self.use.kind == "shield" and self.shield_ticks >= world.rules.shield_raise_ticks and self.holding_shield()

    def damage_shield(self, world: "SimWorld", amount: int) -> None:
        inv = self.inventory
        for which in ("off", "main"):
            st: SimStack | None = inv.offhand if which == "off" else inv.held
            if st is not None and st.item == "minecraft:shield":
                st.damage += amount
                if st.damage >= world.items.get(st.item).durability:
                    if which == "off":
                        inv.offhand = None
                    else:
                        inv.main[inv.selected] = None
                    world.play_sound("subtitles.item.shield.break", self.dim, self.pos)
                    self.use = UseState("none")
                return

    # -- misc ---------------------------------------------------------------------------------------------------------
    @property
    def in_gui(self) -> bool:
        return self.window is not None

    def snapshot(self) -> dict[str, Any]:
        return {
            "dim": self.dim.value,
            "pos": (round(self.x, 4), round(self.y, 4), round(self.z, 4)),
            "yaw": round(self.yaw, 4),
            "pitch": round(self.pitch, 4),
            "health": round(self.health, 4),
            "hunger": self.hunger,
            "saturation": round(self.saturation, 4),
            "alive": self.alive,
            "inventory": sorted((k[0], k[1] or "", v) for k, v in self.inventory.counts().items()),
        }
