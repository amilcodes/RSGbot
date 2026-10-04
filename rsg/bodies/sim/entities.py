"""Non-mob entities: dropped items, projectiles, the thrown eye of ender, area clouds.

Dropped items age only while *loaded* (``SimWorld.is_loaded``): in the player's dimension
within the loaded radius, or inside the always-loaded Overworld spawn chunks. They
despawn after the core fact ``items.despawn_ticks_loaded`` ticks of loaded time, are
destroyed by lava (``lava.destroys_items``), fire and explosions, and vanish in the void.
Since the Nether is never loaded while the player is elsewhere, Nether item timers freeze
while the player is in the Overworld (``nether.frozen_while_player_in_overworld``).
"""

import math
from typing import TYPE_CHECKING, Any

from rsg.core.units import Dimension

from .inventory import SimStack
from .physics import AABB, move_entity, ray_aabb, raycast_blocks

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["AreaCloud", "Entity", "EyeOfEnder", "ItemEntity", "Projectile"]


class Entity:
    kind: str = "entity"
    width: float = 0.6
    height: float = 1.8
    category: str = "misc"  # monster | creature | misc | item | projectile
    gravity: float = 0.08
    drag: float = 0.98

    def __init__(self, dim: Dimension, x: float, y: float, z: float) -> None:
        self.id = 0
        self.dim = dim
        self.x, self.y, self.z = float(x), float(y), float(z)
        self.vx = self.vy = self.vz = 0.0
        self.yaw = 0.0
        self.on_ground = False
        self.removed = False
        self.persistent = True
        self.age = 0
        self.fall_distance = 0.0

    # -- geometry ------------------------------------------------------------------------------------------------
    def box(self) -> AABB:
        return AABB.of_entity(self.x, self.y, self.z, self.width, self.height)

    def eye(self) -> tuple[float, float, float]:
        return (self.x, self.y + self.height * 0.85, self.z)

    def center(self) -> tuple[float, float, float]:
        return (self.x, self.y + self.height / 2, self.z)

    @property
    def pos(self) -> tuple[float, float, float]:
        return (self.x, self.y, self.z)

    def distance_to(self, x: float, y: float, z: float) -> float:
        return math.sqrt((self.x - x) ** 2 + (self.y - y) ** 2 + (self.z - z) ** 2)

    def remove(self, world: "SimWorld") -> None:
        self.removed = True

    # -- perception ----------------------------------------------------------------------------------------------
    def detection_cls(self) -> str:
        return f"entity.minecraft.{self.kind}"

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        return ()

    def counts_for_f3(self) -> bool:
        return True

    # -- simulation ------------------------------------------------------------------------------------------------
    def tick(self, world: "SimWorld") -> None:
        self.age += 1

    def physics(self, world: "SimWorld", *, step: float = 0.0) -> None:
        store = world.store(self.dim)
        self.vy -= self.gravity
        res = move_entity(store, self.box(), self.vx, self.vy, self.vz, on_ground=self.on_ground, step_height=step)
        self.x += res.dx
        self.y += res.dy
        self.z += res.dz
        if res.dy < 0:
            self.fall_distance -= res.dy
        self.on_ground = res.on_ground
        if res.on_ground or abs(res.dy - self.vy) > 1e-9:
            self.vy = 0.0
        if res.hit_horizontal:
            if abs(res.dx) < abs(self.vx) - 1e-9:
                self.vx = 0.0
            if abs(res.dz) < abs(self.vz) - 1e-9:
                self.vz = 0.0
        f = 0.6 if self.on_ground else 0.91
        self.vx *= f
        self.vz *= f
        self.vy *= self.drag
        if self.y < world.void_y:
            self.remove(world)


class ItemEntity(Entity):
    kind = "item"
    width = 0.25
    height = 0.25
    category = "item"
    gravity = 0.04

    def __init__(self, dim: Dimension, x: float, y: float, z: float, stack: SimStack, pickup_delay: int = 10) -> None:
        super().__init__(dim, x, y, z)
        self.stack = stack
        self.pickup_delay = pickup_delay
        self.loaded_age = 0
        self.thrown_by_player = False

    def detection_cls(self) -> str:
        return "item." + self.stack.item.replace(":", ".", 1)

    def tick(self, world: "SimWorld") -> None:
        self.age += 1
        if self.pickup_delay > 0:
            self.pickup_delay -= 1
        store = world.store(self.dim)
        bx, by, bz = math.floor(self.x), math.floor(self.y + 0.05), math.floor(self.z)
        b = store.get(bx, by, bz)
        reg = store.reg
        if b == reg.LAVA or b == reg.FIRE:
            if b == reg.FIRE or world.rules.value("lava.destroys_items") is True:
                world.record("item_destroyed", item=self.stack.item, count=self.stack.count, cause="lava" if b == reg.LAVA else "fire", dim=self.dim.value)
                self.remove(world)
                return
        if reg.FLUID[b] == "water":
            self.vy = min(self.vy + 0.05, 0.06)
            self.vx *= 0.9
            self.vz *= 0.9
        if self.on_ground and abs(self.vx) < 1e-3 and abs(self.vz) < 1e-3 and self.vy <= 0:
            # resting: only re-check support
            if not reg.SOLID[store.get(bx, math.floor(self.y - 0.01), bz)]:
                self.on_ground = False
        else:
            self.physics(world)

    def age_loaded(self, world: "SimWorld") -> None:
        self.loaded_age += 1
        if self.loaded_age >= world.rules.item_despawn_ticks:
            world.record("item_despawned", item=self.stack.item, count=self.stack.count, dim=self.dim.value)
            self.remove(world)


class Projectile(Entity):
    """Arrows, snowballs, pearls, fireballs, splash potions. ``owner`` is "player" or a mob id."""

    width = 0.25
    height = 0.25
    category = "projectile"

    def __init__(self, kind: str, dim: Dimension, x: float, y: float, z: float, vx: float, vy: float, vz: float, *, owner: str | int, gravity: float = 0.0, drag: float = 1.0, damage: float = 0.0, data: dict[str, Any] | None = None) -> None:
        super().__init__(dim, x, y, z)
        self.kind = kind
        self.vx, self.vy, self.vz = vx, vy, vz
        self.owner = owner
        self.gravity = gravity
        self.drag = drag
        self.damage = damage
        self.data = dict(data or {})
        self.lifetime = 0

    def detection_cls(self) -> str:
        return f"entity.minecraft.{self.kind}"

    def counts_for_f3(self) -> bool:
        return True

    def tick(self, world: "SimWorld") -> None:
        self.age += 1
        self.lifetime += 1
        if self.lifetime > int(world.rules.projectiles["lifetime_ticks"]):
            self.remove(world)
            return
        store = world.store(self.dim)
        speed = math.sqrt(self.vx ** 2 + self.vy ** 2 + self.vz ** 2)
        if speed < 1e-9:
            self.remove(world)
            return
        solid = store.reg.SOLID
        bh = raycast_blocks(store, (self.x, self.y, self.z), (self.vx, self.vy, self.vz), speed, lambda b, m: solid[b])
        limit = bh.distance if bh else speed
        best: tuple[float, Any] | None = None
        dirn = (self.vx / speed, self.vy / speed, self.vz / speed)
        pl = world.player
        if self.owner != "player" and pl.alive and pl.dim is self.dim:
            t = ray_aabb(self.x, self.y, self.z, *dirn, pl.box().inflate(0.3))
            if t is not None and t <= limit:
                best = (t, pl)
        for e in world.entities_near(self.dim, (self.x, self.y, self.z), speed + 4.0):
            if e is self or e.removed or e.id == self.owner or e.category in ("item", "projectile"):
                continue
            boxes = e.hit_boxes(world) if hasattr(e, "hit_boxes") else [e.box()]
            for hb in boxes:
                t = ray_aabb(self.x, self.y, self.z, *dirn, hb.inflate(0.3))
                if t is not None and t <= limit and (best is None or t < best[0]):
                    best = (t, e)
        if best is not None:
            t, target = best
            self.x, self.y, self.z = self.x + dirn[0] * t, self.y + dirn[1] * t, self.z + dirn[2] * t
            world.projectile_hit_entity(self, target)
            return
        if bh is not None:
            self.x, self.y, self.z = bh.point
            world.projectile_hit_block(self, bh)
            return
        self.x += self.vx
        self.y += self.vy
        self.z += self.vz
        self.vx *= self.drag
        self.vy = self.vy * self.drag - self.gravity
        self.vz *= self.drag
        if self.y < world.void_y:
            self.remove(world)


class EyeOfEnder(Entity):
    """A thrown eye: flies toward the stronghold, rises (far) or sinks (near), then drops or shatters."""

    kind = "eye_of_ender"
    width = 0.25
    height = 0.25
    category = "projectile"

    def __init__(self, dim: Dimension, x: float, y: float, z: float, target: tuple[float, float], throw_id: int, *, max_flight: float, sink_distance: float, rise: float, flight_ticks: int, shatters: bool, thrown_from: tuple[float, float, float]) -> None:
        super().__init__(dim, x, y, z)
        self.throw_id = throw_id
        self.thrown_from = thrown_from
        dx, dz = target[0] - x, target[1] - z
        d = math.hypot(dx, dz)
        self.horizontal_distance = d
        self.rising = d > sink_distance
        reach = min(d, max_flight)
        self.tx = x + (dx / d * reach if d > 1e-9 else 0.0)
        self.tz = z + (dz / d * reach if d > 1e-9 else 0.0)
        self.ty = y + rise if self.rising else y - 1.0
        self.flight_ticks = flight_ticks
        self.shatters = shatters
        self.outcome = "in_flight"
        self.path: list[tuple[int, float, float, float]] = []

    def detection_cls(self) -> str:
        return "eye_of_ender"

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        # no "rising"/"sinking" label: no single frame shows it; the eye track derives the
        # behaviour from successive sightings (perception.eye_track)
        return ()

    def tick(self, world: "SimWorld") -> None:
        self.age += 1
        k = min(1.0, 3.0 / max(1, self.flight_ticks - self.age + 3))
        self.x += (self.tx - self.x) * k
        self.y += (self.ty - self.y) * k
        self.z += (self.tz - self.z) * k
        self.path.append((world.tick, self.x, self.y, self.z))
        if self.age >= self.flight_ticks:
            if self.shatters:
                self.outcome = "shattered"
                world.play_sound("subtitles.entity.ender_eye.death", self.dim, self.pos)
            else:
                self.outcome = "dropped"
                world.drop_item(self.dim, (self.x, self.y, self.z), SimStack("minecraft:ender_eye", 1), pickup_delay=10)
            world.finish_eye(self)
            self.remove(world)


class AreaCloud(Entity):
    """Dragon breath / dragon fireball cloud: magic damage per second inside the radius."""

    kind = "area_effect_cloud"
    category = "misc"
    gravity = 0.0

    def __init__(self, dim: Dimension, x: float, y: float, z: float, radius: float, duration: int, dps: float) -> None:
        super().__init__(dim, x, y, z)
        self.radius = radius
        self.duration = duration
        self.dps = dps
        self.width = radius * 2
        self.height = 1.0

    def detection_cls(self) -> str:
        return "hazard.dragon_breath"

    def counts_for_f3(self) -> bool:
        return True

    def tick(self, world: "SimWorld") -> None:
        from .damage import DamageKind, hurt_player

        self.age += 1
        if self.age > self.duration:
            self.remove(world)
            return
        pl = world.player
        if pl.alive and pl.dim is self.dim and self.age % 10 == 0:
            if math.hypot(pl.x - self.x, pl.z - self.z) <= self.radius and -1.0 <= pl.y - self.y <= 2.0:
                hurt_player(world, self.dps / 2.0, DamageKind.DRAGON_BREATH, source="dragon_breath", blockable=False)

    def box(self) -> AABB:
        return AABB(self.x - self.radius, self.y, self.z - self.radius, self.x + self.radius, self.y + 1.0, self.z + self.radius)
