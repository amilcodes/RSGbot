"""Simplified mobs. Every combat number comes from facts (core first, ``sim.mobs`` second).

Behaviour summary (all deterministic given the world seed):

* Melee mobs steer straight at the player (no pathfinding), step up one block by
  jumping, refuse to walk into lava, fire or drops deeper than three blocks, and hit
  when within the reach given by ``sim.combat.melee_reach_formula``. Line of sight is
  NOT required for the hit while ``bug.mc2310_corner_hits`` resolves true (MC-2310);
  geometry still applies, so a mob 2.9 blocks tall never enters a 2-high space.
* Creeper: 1.16.1 swell model. Swelling starts within ``creeper.fuse.trigger_blocks``
  with line of sight; each tick the swell counter rises by one while the player stays
  within ``cancel_blocks`` in sight and otherwise falls by one (never below zero), so a
  re-trigger resumes from the partial swell. It explodes at the player's level (its feet)
  when the counter reaches ``fuse_s`` in ticks.
* Enderman: provoked by a head stare of ``enderman.provoke_look`` (seconds, range) or a
  hit; teleports only to spots with three free blocks; dodges projectiles; hurt by water.
* Blaze: charge / volley / rest from ``blaze.attack_cycle``, both needing line of sight;
  melee within two blocks; rods only when killed by the player.
* Piglin: neutral to a player wearing gold armour; angered by hits (and then never
  barters), by gold/chest breaking within ``piglin.gold_anger_radius`` (no line of sight
  needed) and by chest opening in view; adults pick up one gold ingot, admire it for
  ``barter.examine_seconds`` and throw a draw from ``barter.table_1_16_1`` toward the
  player; babies keep the gold.
* Ghast, wither skeleton, zombified piglin (group anger), hoglin (avoids warped fungus
  and portals), iron golem (cannot hit targets ``golem.cannot_attack_above`` higher),
  silverfish (call for help), passive animals.
* Threat-response additions: husk (a zombie that does not burn), stray, magma cube
  (sizes, jumps, Player.touch contact damage with line of sight, splitting), spiders that
  climb and descend walls, a creeper whose fall shortens its fuse, targeted mobs that walk
  off higher drops (``Mob.getMaxFallDistance``), scripted ``waypoints`` for scenario set-up,
  and mob sounds from ``sim.mob_sounds`` (ambient on the vanilla timer, angry ambient while
  targeting, shoot / attack / hurt / death, footsteps by distance walked). Melee reach stays
  distance-only (MC-2310): a wide mob (hoglin, spider) still hits through a one-block wall.
"""

import math
from typing import TYPE_CHECKING, Any

from rsg.core.items import GOLD_ARMOUR_ITEMS
from rsg.core.units import Dimension

from .damage import DamageKind, hurt_player
from .entities import Entity, ItemEntity, Projectile
from .inventory import SimStack
from .physics import AABB, has_collision, line_of_sight, move_entity

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["MOB_CLASSES", "Husk", "MagmaCube", "Mob", "Spider", "Stray", "barter_stack", "make_mob"]

_FACT_HEALTH = {"blaze": "blaze.health", "silverfish": "silverfish.health", "iron_golem": "golem.health"}


class Mob(Entity):
    hostile = True
    flying = False

    def __init__(self, world: "SimWorld", kind: str, dim: Dimension, x: float, y: float, z: float, *, persistent: bool = False, baby: bool = False) -> None:
        super().__init__(dim, x, y, z)
        st = world.rules.mobs[kind]
        self.kind = kind
        self.stats = st
        self.category = str(st["category"])
        self.baby = baby
        scale = 0.5 if baby else 1.0
        self.width = float(st["w"]) * scale
        self.height = float(st["h"]) * scale
        fact = _FACT_HEALTH.get(kind)
        self.max_health = world.rules.num(fact) if fact else float(st["health"])
        self.health = self.max_health
        self.normal_damage = float(st["damage"])
        self.attack_interval = int(st["interval"])
        self.follow = float(st.get("follow", 16))
        self.armor = float(st.get("armor", 0))
        self.fire_immune = bool(st.get("fire_immune", False))
        self.burns_in_day = bool(st.get("burns", False))
        mm = world.rules.mob_motion
        self.speed = float(mm["speeds"].get(kind, 2.0)) / world.rules.tps * (1.5 if baby else 1.0)
        self.attack_cd = 0
        self.hurt_time = 0
        self.last_hurt = 0.0
        self.fire_ticks = 0
        self.aggro = False
        self.angry_ticks = 0
        self.wander: tuple[float, float] | None = None
        self.wander_timer = 0
        self.persistent = persistent
        self.killed_by_player = False
        self.last_player_hit = -(10**9)
        self.lost_sight_ticks = 0
        sounds = world.rules.table("mob_sounds")
        self.sounds: dict[str, str] = dict(sounds["kinds"].get(kind, {}))
        self.ambient_time = -int(sounds["ambient_interval_ticks"])
        self.move_dist = 0.0
        self.next_step = 1.0
        # scenario scripting: walk these (x, y, z) points in order before the normal AI runs
        self.waypoints: list[tuple[float, float, float]] = []
        self.last_move: Any = None

    # -- perception helpers -------------------------------------------------------------------------------------
    def can_see_player(self, world: "SimWorld") -> bool:
        p = world.player
        if not p.alive or p.dim is not self.dim:
            return False
        return line_of_sight(world.store(self.dim), self.eye(), p.eye())

    def player_distance(self, world: "SimWorld") -> float:
        p = world.player
        if p.dim is not self.dim:
            return math.inf
        return self.distance_to(p.x, p.y, p.z)

    def notices_player(self, world: "SimWorld") -> bool:
        p = world.player
        if not p.alive or p.dim is not self.dim:
            return False
        rng = self.follow * (0.8 if p.sneaking else 1.0)
        d = self.player_distance(world)
        if d > rng:
            return False
        if self.aggro and d <= self.follow:
            return True
        return self.can_see_player(world)

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        t: list[str] = []
        if self.baby:
            t.append("baby")
        if self.aggro or self.angry_ticks > 0:
            t.append("aggro")
        if self.persistent:
            t.append("persistent")
        return tuple(t)

    # -- sounds ------------------------------------------------------------------------------------------------------
    def play(self, world: "SimWorld", slot: str) -> bool:
        """Play this mob's ``slot`` sound (ambient, angry, shoot, attack, step, hurt, death ...)."""
        key = self.sounds.get(slot)
        if not key:
            return False
        world.play_sound(key, self.dim, self.pos)
        return True

    def targeting(self, world: "SimWorld") -> bool:
        """Does the mob currently hold the player as its attack target (angry sounds)?"""
        return bool(self.aggro or self.angry_ticks > 0)

    def ambient_slot(self, world: "SimWorld") -> str:
        """The ambient sound now: the angry one while targeting the player (piglin, hoglin ...)."""
        return "angry" if "angry" in self.sounds and self.targeting(world) else "ambient"

    def sound_tick(self, world: "SimWorld") -> None:
        """Mob.baseTick ambient timer: play when random(divisor) < counter++, then restart."""
        if "ambient" not in self.sounds and "angry" not in self.sounds:
            return
        cfg = world.rules.table("mob_sounds")
        rng = world.rng.stream("sounds")
        if rng.randrange(int(cfg["ambient_chance_divisor"])) < self.ambient_time:
            self.ambient_time = -int(cfg["ambient_interval_ticks"])
            self.play(world, self.ambient_slot(world))
        else:
            self.ambient_time += 1

    def _step_sounds(self, world: "SimWorld", dx: float, dz: float) -> None:
        if not self.on_ground or "step" not in self.sounds:
            return
        self.move_dist += math.hypot(dx, dz) * float(world.rules.table("mob_sounds")["step_distance_factor"])
        if self.move_dist > self.next_step:
            self.next_step = math.floor(self.move_dist) + 1
            self.play(world, "step")

    # -- movement ----------------------------------------------------------------------------------------------------
    def max_drop(self, world: "SimWorld") -> int:
        """Mob.getMaxFallDistance: 3 without a target, more with one (health and difficulty)."""
        mm = world.rules.mob_motion
        if not self.targeting(world):
            return int(mm["untargeted_max_drop"])
        from .formula import compile_formula

        f = mm["creeper_targeted_max_drop_formula"] if self.kind == "creeper" else mm["targeted_max_drop_formula"]
        return int(compile_formula(str(f))(health=self.health, max_health=self.max_health, difficulty=float(mm["difficulty_id"])))

    def _danger_ahead(self, world: "SimWorld", nx: float, nz: float) -> bool:
        store = world.store(self.dim)
        reg = store.reg
        bx, bz = math.floor(nx), math.floor(nz)
        by = math.floor(self.y + 0.01)
        for dy in (0, -1):
            b = store.get(bx, by + dy, bz)
            if b == reg.LAVA or b == reg.FIRE or reg.defs[b].magma:
                return not self.fire_immune
        for drop in range(0, self.max_drop(world) + 1):
            if reg.SOLID[store.get(bx, by - 1 - drop, bz)] or reg.FLUID[store.get(bx, by - 1 - drop, bz)] == "water":
                return False
        return True

    def steer(self, world: "SimWorld", tx: float, ty: float, tz: float, speed: float | None = None, *, keep: float = 0.0) -> None:
        sp = self.speed if speed is None else speed
        dx, dz = tx - self.x, tz - self.z
        d = math.hypot(dx, dz)
        if self.flying:
            dy = ty - self.y
            d3 = math.sqrt(dx * dx + dy * dy + dz * dz)
            if d3 <= keep + 0.05:
                self.vx = self.vy = self.vz = 0.0
                return
            self.vx, self.vy, self.vz = dx / d3 * sp, dy / d3 * sp, dz / d3 * sp
            self.yaw = math.degrees(math.atan2(-dx, dz))
            return
        if ty < self.y - 1.5:
            keep = 0.0  # the target is below: keep closing in (walk off the ledge if the drop allows)
        if d <= keep + 0.05:
            self.vx = self.vz = 0.0
            return
        vx, vz = dx / d * sp, dz / d * sp
        self.yaw = math.degrees(math.atan2(-dx, dz))
        if self._danger_ahead(world, self.x + vx * 4, self.z + vz * 4):
            self.vx = self.vz = 0.0
            return
        self.vx, self.vz = vx, vz

    def physics(self, world: "SimWorld", *, step: float = 0.6) -> None:
        store = world.store(self.dim)
        if self.flying:
            res = move_entity(store, self.box(), self.vx, self.vy, self.vz, on_ground=False)
            self.x += res.dx
            self.y += res.dy
            self.z += res.dz
            return
        moving = abs(self.vx) > 1e-6 or abs(self.vz) > 1e-6
        if not moving and self.on_ground and self.vy == 0.0:
            reg = store.reg
            if reg.SOLID[store.get(math.floor(self.x), math.floor(self.y - 0.01), math.floor(self.z))] or has_collision(store, self.box().offset(0, -0.05, 0)):
                return
            self.on_ground = False
        mm = world.rules.mob_motion
        self.vy -= float(mm["gravity"])
        res = move_entity(store, self.box(), self.vx, self.vy, self.vz, on_ground=self.on_ground, step_height=step)
        self.last_move = res
        self.x += res.dx
        self.y += res.dy
        self.z += res.dz
        if res.dy < 0:
            self.fall_distance -= res.dy
        if res.on_ground:
            landed_from = self.fall_distance
            was_airborne = not self.on_ground
            dmg = world.rules.fall_damage(self.fall_distance)
            if dmg > 0:
                # LivingEntity.causeFallDamage: hostile.big_fall above 4 damage, else small_fall
                cfg = world.rules.table("mob_sounds")
                world.play_sound(str(cfg["fall_big" if dmg > 4 else "fall_small"]), self.dim, self.pos)
                self.hurt(world, dmg, DamageKind.FALL)
            self.fall_distance = 0.0
            self.vy = 0.0
            if was_airborne and not self.removed:
                self.on_land(world, landed_from)
        elif res.hit_ceiling:
            self.vy = 0.0
        else:
            self.vy *= float(mm["vertical_drag"])
        self.on_ground = res.on_ground
        self._step_sounds(world, res.dx, res.dz)
        if res.hit_horizontal and self.on_ground and moving:
            # jump one block if the space above the obstacle is free
            if not has_collision(store, self.box().offset(self.vx * 2, 1.05, self.vz * 2)):
                self.vy = float(mm["jump_velocity"])
                self.on_ground = False

    def on_land(self, world: "SimWorld", fall_distance: float) -> None:
        """Called once when the mob touches down after being airborne."""

    # -- life -----------------------------------------------------------------------------------------------------------
    def tick(self, world: "SimWorld") -> None:
        self.age += 1
        if self.hurt_time > 0:
            self.hurt_time -= 1
        if self.attack_cd > 0:
            self.attack_cd -= 1
        if self.angry_ticks > 0:
            self.angry_ticks -= 1
            if self.angry_ticks == 0 and self.kind not in ("zombie", "husk", "skeleton", "stray", "spider", "creeper", "blaze", "ghast", "wither_skeleton", "silverfish", "hoglin", "magma_cube"):
                self.aggro = False
        self.environment(world)
        if self.removed:
            return
        self.sound_tick(world)
        if self.waypoints:
            self.follow_waypoints(world)
        else:
            self.ai(world)
        self.physics(world)

    def follow_waypoints(self, world: "SimWorld") -> None:
        """Scenario scripting: walk to the next waypoint (no attack) and drop it once reached."""
        tx, ty, tz = self.waypoints[0]
        if math.hypot(tx - self.x, tz - self.z) < 0.35:
            self.waypoints.pop(0)
            self.vx = self.vz = 0.0
            return
        self.steer(world, tx, ty, tz)

    def environment(self, world: "SimWorld") -> None:
        store = world.store(self.dim)
        reg = store.reg
        mm = world.rules.mob_motion
        bx, by, bz = math.floor(self.x), math.floor(self.y + 0.1), math.floor(self.z)
        b = store.get(bx, by, bz)
        if b == reg.LAVA and not self.fire_immune:
            self.hurt(world, world.lava_contact_hp(), DamageKind.LAVA)
            self.fire_ticks = int(mm["lava_fire_ticks"])
        elif b == reg.FIRE and not self.fire_immune:
            self.hurt(world, float(mm["fire_contact_damage"]), DamageKind.FIRE)
            self.fire_ticks = max(self.fire_ticks, int(mm["fire_block_ticks"]))
        if self.burns_in_day and self.dim is Dimension.OVERWORLD and world.is_day() and store.sky_exposed(bx, math.floor(self.y + self.height), bz) and reg.FLUID[b] != "water":
            self.fire_ticks = max(self.fire_ticks, int(mm["sunburn_ticks"]))
        if reg.FLUID[b] == "water":
            self.fire_ticks = 0
        if self.fire_ticks > 0:
            # Entity.baseTick: burn when the counter is a multiple of the interval, THEN count
            # down (a sunlit undead re-lit to 8 s every tick keeps burning)
            if not self.fire_immune and self.fire_ticks % int(mm["burn_interval_ticks"]) == 0:
                self.hurt(world, float(mm["burn_damage"]), DamageKind.ON_FIRE)
            self.fire_ticks -= 1
        if self.y < world.void_y:
            self.remove(world)

    def ai(self, world: "SimWorld") -> None:
        if self.hostile and self.notices_player(world):
            self.aggro = True
            p = world.player
            self.steer(world, p.x, p.y, p.z, keep=0.6)
            self.try_melee(world)
        else:
            self.idle(world)

    def idle(self, world: "SimWorld") -> None:
        mm = world.rules.mob_motion
        self.wander_timer -= 1
        rng = world.rng.stream("mobs")
        if self.wander is None or self.wander_timer <= 0:
            self.wander_timer = int(mm["wander_interval_ticks"])
            if rng.random() < 0.5:
                self.wander = (self.x + rng.uniform(-8, 8), self.z + rng.uniform(-8, 8))
            else:
                self.wander = None
        if self.wander is not None:
            if math.hypot(self.wander[0] - self.x, self.wander[1] - self.z) < 0.7:
                self.wander = None
                self.vx = self.vz = 0.0
            else:
                self.steer(world, self.wander[0], self.y, self.wander[1], self.speed * 0.5)
        else:
            self.vx = self.vz = 0.0
            if self.flying:
                self.vy = 0.0

    def melee_damage(self, world: "SimWorld") -> tuple[float, bool]:
        """(damage, already_scaled) for one melee hit."""
        return self.normal_damage, False

    def can_reach_player(self, world: "SimWorld") -> bool:
        p = world.player
        if p.dim is not self.dim or not p.alive:
            return False
        reach = world.rules.mob_reach(self.width, p.width)
        d = self.distance_to(p.x, p.y, p.z)
        if d > reach:
            return False
        if world.rules.value("bug.mc2310_corner_hits") is True:
            return True
        return self.can_see_player(world)

    def try_melee(self, world: "SimWorld") -> bool:
        if self.attack_cd > 0 or self.normal_damage <= 0 or not self.can_reach_player(world):
            return False
        dmg, scaled = self.melee_damage(world)
        self.attack_cd = self.attack_interval
        lost = hurt_player(world, dmg, DamageKind.MELEE, source_pos=self.center(), source=self.kind, already_scaled=scaled)
        self.on_melee_hit(world, lost)
        return True

    def on_melee_hit(self, world: "SimWorld", lost: float) -> None:
        pass

    def hurt(self, world: "SimWorld", amount: float, kind: DamageKind, *, by_player: bool = False, source_pos: tuple[float, float, float] | None = None) -> bool:
        """Damage this mob. Returns True when it died."""
        if self.removed or amount <= 0:
            return False
        if self.fire_immune and kind in (DamageKind.LAVA, DamageKind.FIRE, DamageKind.ON_FIRE, DamageKind.MAGMA):
            return False
        if self.armor > 0 and kind in (DamageKind.MELEE, DamageKind.PROJECTILE, DamageKind.EXPLOSION):
            amount = world.rules.armor_reduce(amount, self.armor, 0.0)
        if self.hurt_time > 0:
            if amount <= self.last_hurt:
                return False
            amount, self.last_hurt = amount - self.last_hurt, amount
        else:
            self.last_hurt = amount
            self.hurt_time = int(world.rules.player["immunity_ticks"])
        self.health -= amount
        if by_player:
            self.last_player_hit = world.tick
            self.on_hurt_by_player(world)
            if source_pos is not None:
                dx, dz = self.x - source_pos[0], self.z - source_pos[2]
                d = math.hypot(dx, dz) or 1.0
                kb = float(world.rules.combat["knockback_blocks"])
                self.vx += dx / d * kb
                self.vz += dz / d * kb
                if not self.flying:
                    self.vy = 0.3
                    self.on_ground = False
        # vanilla kill credit: the player hit it within the last sim.combat.kill_credit_ticks
        self.killed_by_player = world.tick - self.last_player_hit <= int(world.rules.combat["kill_credit_ticks"])
        world.record("mob_hurt", mob=self.kind, id=self.id, amount=round(amount, 3), kind=kind.value, by_player=by_player, health=round(self.health, 3))
        if self.health <= 0:
            self.die(world)
            return True
        self.play(world, "hurt")
        self.on_survived_hit(world, by_player)
        return False

    def hurt_by_explosion(self, world: "SimWorld", raw: float, source: str, center: tuple[float, float, float]) -> None:
        self.hurt(world, raw, DamageKind.EXPLOSION, by_player=False)

    def on_hurt_by_player(self, world: "SimWorld") -> None:
        self.aggro = True
        self.angry_ticks = int(world.rules.mob_motion["piglin_anger_ticks"])

    def on_survived_hit(self, world: "SimWorld", by_player: bool) -> None:
        pass

    def drops(self, world: "SimWorld") -> list[SimStack]:
        rng = world.rng.stream("loot")
        out: list[SimStack] = []
        for item, lo, hi, chance in self.stats.get("drops", []):
            if rng.random() <= float(chance):
                n = rng.randint(int(lo), int(hi))
                if n > 0:
                    out.append(SimStack(str(item), n))
        return out

    def die(self, world: "SimWorld") -> None:
        if self.removed:
            return
        for st in self.drops(world):
            world.drop_item(self.dim, self.center(), st, pickup_delay=10)
        self.play(world, "death")
        world.record("mob_killed", mob=self.kind, id=self.id, by_player=self.killed_by_player, dim=self.dim.value, pos=(round(self.x, 2), round(self.y, 2), round(self.z, 2)))
        self.remove(world)


class Zombie(Mob):
    pass


class Husk(Zombie):
    """A zombie that does not burn in daylight (``sim.mobs.husk.burns`` false)."""


class Spider(Mob):
    """Wall climber (WallClimberNavigation, simplified): pushing into a wall while the target
    is not below makes it climb (``spider_climb_velocity``); with the target below it walks off
    a ledge and hugs the wall it left, descending at most ``climb_max_descent`` per tick with no
    fall damage. A drop is never a danger for it. Its 1.4 box never fits a 1-wide gap."""

    WALL_CONTACT = 0.35  # blocks: a tick or two of overshoot past the ledge still counts as on the wall

    def ai(self, world: "SimWorld") -> None:
        if not self.aggro and self.dim is Dimension.OVERWORLD and world.light_at(self.dim, self.x, self.y + 0.5, self.z) > 11:
            self.idle(world)
            return
        if self.aggro and not self.on_ground and self._target_below(world) and self.on_wall(world):
            self.vx = self.vz = 0.0  # hug the wall on the way down
            return
        super().ai(world)

    def _target_below(self, world: "SimWorld") -> bool:
        p = world.player
        return p.alive and p.dim is self.dim and self.y - p.y > 1.0

    def on_wall(self, world: "SimWorld", tol: float | None = None) -> bool:
        t = self.WALL_CONTACT if tol is None else tol
        return has_collision(world.store(self.dim), self.box().inflate(t, -0.05, t))

    def _danger_ahead(self, world: "SimWorld", nx: float, nz: float) -> bool:
        store = world.store(self.dim)
        reg = store.reg
        bx, bz = math.floor(nx), math.floor(nz)
        by = math.floor(self.y + 0.01)
        for dy in (0, -1):
            b = store.get(bx, by + dy, bz)
            if b == reg.LAVA or b == reg.FIRE or reg.defs[b].magma:
                return True
        return False

    def physics(self, world: "SimWorld", *, step: float = 0.6) -> None:
        moving = abs(self.vx) > 1e-6 or abs(self.vz) > 1e-6
        self.last_move = None
        super().physics(world, step=step)
        res = self.last_move
        if self.removed or res is None:
            return
        mm = world.rules.mob_motion
        if res.hit_horizontal and moving and not (self.aggro and self._target_below(world)):
            self.vy = float(mm["spider_climb_velocity"])
            self.on_ground = False
            self.fall_distance = 0.0
        elif not self.on_ground and self.on_wall(world):
            self.vy = max(self.vy, -float(mm["climb_max_descent"]))
            self.fall_distance = 0.0


class Skeleton(Mob):
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.shoot_cd = 20

    def ai(self, world: "SimWorld") -> None:
        if self.shoot_cd > 0:
            self.shoot_cd -= 1
        if not self.notices_player(world):
            self.idle(world)
            return
        self.aggro = True
        p = world.player
        rng_cfg = self.stats["ranged"]
        d = self.player_distance(world)
        if d < 4.0:
            self.steer(world, 2 * self.x - p.x, p.y, 2 * self.z - p.z)  # back off
        elif d > float(rng_cfg["range"]) * 0.8:
            self.steer(world, p.x, p.y, p.z)
        else:
            self.vx = self.vz = 0.0
        if self.shoot_cd <= 0 and d <= float(rng_cfg["range"]) and self.can_see_player(world):
            self.shoot_cd = int(rng_cfg["interval"])
            lo, hi = rng_cfg["damage"]
            dmg = world.rng.stream("combat").uniform(float(lo), float(hi))
            self.play(world, "shoot")
            world.record("mob_shot", mob=self.kind, id=self.id, distance=round(d, 2))
            world.shoot_at_player(
                self,
                "arrow",
                speed=float(rng_cfg["arrow_speed"]),
                damage=dmg,
                inaccuracy_deg=float(rng_cfg["inaccuracy_deg"]),
                gravity=float(world.rules.projectiles["arrow"]["gravity"]),
            )


class Stray(Skeleton):
    """A skeleton with stray sounds (its Slowness arrows are not modelled)."""


class Creeper(Mob):
    """1.16.1 swell model (Creeper.tick + SwellGoal).

    ``swell`` counts up by one per tick while the swell goal holds the player in sight
    within ``cancel_blocks`` and counts down by one otherwise; it never resets to zero at
    once, so walking out of range and back in resumes from the partial swell. The goal
    engages within ``trigger_blocks`` (or whenever ``swell`` is already positive) and the
    creeper stands still while it is engaged. ``fuse`` (= ``swell - 1`` while swelling,
    -1 otherwise) is kept for readers of the old attribute.
    """

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.swell = 0
        self.swell_dir = -1

    @property
    def fuse(self) -> int:
        return self.swell - 1 if self.swell > 0 else -1

    @property
    def fusing(self) -> bool:
        return self.swell > 0

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        t = super().tags(world)
        return t + (("charging", "fusing") if self.swell > 0 else ())

    def ai(self, world: "SimWorld") -> None:
        r = world.rules
        p = world.player
        sees = self.can_see_player(world) if p.dim is self.dim and p.alive else False
        d = self.player_distance(world)
        goal = p.alive and p.dim is self.dim and (self.swell > 0 or d <= r.creeper_trigger_blocks)
        if goal:
            new_dir = 1 if (sees and d <= r.creeper_cancel_blocks) else -1
            if new_dir > 0 and self.swell == 0:
                world.play_sound("subtitles.entity.creeper.primed", self.dim, self.pos)
                world.record("creeper_fuse_started", id=self.id, distance=round(d, 3))
            elif new_dir < 0 and self.swell_dir > 0:
                world.record("creeper_fuse_cancelled", id=self.id, distance=round(d, 3), swell=self.swell)
            self.swell_dir = new_dir
        elif self.swell_dir > 0:
            self.swell_dir = -1
            world.record("creeper_fuse_cancelled", id=self.id, distance=round(d, 3), swell=self.swell)
        self.swell = max(0, self.swell + self.swell_dir)
        if self.swell >= r.creeper_fuse_ticks:
            # 1.16.1 Creeper.explodeCreeper: the explosion is centred on the creeper's feet
            center = (self.x, self.y, self.z)
            self.remove(world)
            world.explode(self.dim, center, r.explosion_powers["creeper"], source="creeper", exclude_entity=self.id)
            return
        if goal:
            self.vx = self.vz = 0.0
            return
        if self.notices_player(world):
            self.aggro = True
            self.steer(world, p.x, p.y, p.z, keep=1.5)
        else:
            self.idle(world)

    def on_land(self, world: "SimWorld", fall_distance: float) -> None:
        """Creeper.causeFallDamage: the fall adds to the swell (capped short of the fuse), so a
        creeper that dropped near the player blows sooner and, swell already above 0, without
        the primed hiss."""
        if fall_distance <= 0:
            return
        mm = world.rules.mob_motion
        cap = world.rules.creeper_fuse_ticks - int(mm["creeper_fall_swell_cap_margin"])
        boosted = int(self.swell + fall_distance * float(mm["creeper_fall_swell_per_block"]))
        self.swell = min(cap, boosted)
        world.record("creeper_fall_swell", id=self.id, fall=round(fall_distance, 2), swell=self.swell)


class Enderman(Mob):
    hostile = False

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.stare_ticks = 0

    def head(self) -> tuple[float, float, float]:
        return (self.x, self.y + self.height - 0.25, self.z)

    def melee_damage(self, world: "SimWorld") -> tuple[float, bool]:
        return world.rules.num("enderman.damage_easy"), True

    def _stared_at(self, world: "SimWorld") -> bool:
        p = world.player
        if not p.alive or p.dim is not self.dim or p.inventory.armor.get("head") is not None and p.inventory.armor["head"].item == "minecraft:carved_pumpkin":
            return False
        ticks, rng = world.rules.enderman_provoke
        hx, hy, hz = self.head()
        ex, ey, ez = p.eye()
        dx, dy, dz = hx - ex, hy - ey, hz - ez
        d = math.sqrt(dx * dx + dy * dy + dz * dz)
        if d > rng or d < 1e-6:
            return False
        lx, ly, lz = p.look_vec()
        cos = (dx * lx + dy * ly + dz * lz) / d
        tol = float(world.rules.mob_motion["enderman_head_tolerance_blocks"])
        if cos < math.cos(math.atan2(tol, d)):
            return False
        return line_of_sight(world.store(self.dim), (ex, ey, ez), (hx, hy, hz))

    def provoke(self, world: "SimWorld") -> None:
        if not self.aggro:
            self.aggro = True
            world.play_sound("subtitles.entity.enderman.stare", self.dim, self.pos)
            world.record("enderman_provoked", id=self.id)

    def ai(self, world: "SimWorld") -> None:
        ticks, _ = world.rules.enderman_provoke
        if not self.aggro:
            if self._stared_at(world):
                self.stare_ticks += 1
                if self.stare_ticks >= ticks:
                    self.provoke(world)
            else:
                self.stare_ticks = 0
        if self.aggro and world.player.alive and world.player.dim is self.dim:
            p = world.player
            d = self.player_distance(world)
            if d > 16 or (d > 3 and self.age % 60 == 0 and not self.can_see_player(world)):
                self.teleport_near(world, p.x, p.y, p.z, 2.0, 6.0)
            self.steer(world, p.x, p.y, p.z, keep=0.5)
            self.try_melee(world)
            return
        self.idle(world)

    def teleport_near(self, world: "SimWorld", cx: float, cy: float, cz: float, rmin: float, rmax: float) -> bool:
        store = world.store(self.dim)
        reg = store.reg
        rng = world.rng.stream("mobs")
        for _ in range(16):
            ang = rng.random() * 2 * math.pi
            rr = rng.uniform(rmin, rmax)
            x, z = cx + math.cos(ang) * rr, cz + math.sin(ang) * rr
            for dy in range(4, -6, -1):
                y = math.floor(cy) + dy
                bx, bz = math.floor(x), math.floor(z)
                below = store.get(bx, y - 1, bz)
                if not reg.SOLID[below] or reg.FLUID[below]:
                    continue
                box = AABB.of_entity(bx + 0.5, y, bz + 0.5, self.width, self.height)
                if has_collision(store, box):
                    continue
                if any(reg.FLUID[store.get(bx, y + k, bz)] for k in range(3)):
                    continue
                self.x, self.y, self.z = bx + 0.5, float(y), bz + 0.5
                self.vx = self.vy = self.vz = 0.0
                world.play_sound("subtitles.entity.enderman.teleport", self.dim, self.pos)
                return True
        return False

    def environment(self, world: "SimWorld") -> None:
        super().environment(world)
        store = world.store(self.dim)
        b = store.get(math.floor(self.x), math.floor(self.y + 0.5), math.floor(self.z))
        if store.reg.FLUID[b] == "water" and not self.removed:
            self.hurt(world, 1.0, DamageKind.DROWN)
            if not self.removed:
                self.teleport_near(world, self.x, self.y, self.z, 4.0, float(world.rules.mob_motion["enderman_teleport_range"]))

    def on_hurt_by_player(self, world: "SimWorld") -> None:
        self.provoke(world)

    def on_survived_hit(self, world: "SimWorld", by_player: bool) -> None:
        if world.rng.stream("mobs").random() < float(world.rules.mob_motion["enderman_teleport_on_hit_chance"]):
            self.teleport_near(world, self.x, self.y, self.z, 4.0, float(world.rules.mob_motion["enderman_teleport_range"]))

    def drops(self, world: "SimWorld") -> list[SimStack]:
        out = super().drops(world)
        if self.killed_by_player and world.rng.stream("loot").random() < world.rules.num("enderman.pearl_drop_chance"):
            out.append(SimStack("minecraft:ender_pearl", 1))
        return out


class Blaze(Mob):
    flying = True

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.state = "idle"
        self.timer = 0
        self.shots = 0
        world = a[0]
        mm = world.rules.mob_motion
        rng = world.rng.stream("mobs")
        lo, hi = mm["blaze_preferred_range"]
        self.standoff = rng.uniform(float(lo), float(hi))
        self.hover_lo, self.hover_hi = (float(v) for v in mm["blaze_hover_offset"])
        self.hover = rng.uniform(self.hover_lo, self.hover_hi)
        self.hover_redraw = int(mm["blaze_hover_redraw_ticks"])

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        t = super().tags(world)
        return t + (("charging",) if self.state in ("charging", "firing") else ())

    def melee_damage(self, world: "SimWorld") -> tuple[float, bool]:
        return world.rules.num("blaze.melee_damage_easy"), True

    def can_reach_player(self, world: "SimWorld") -> bool:
        return self.player_distance(world) <= 2.0 and self.can_see_player(world)

    def ai(self, world: "SimWorld") -> None:
        cyc = world.rules.blaze_cycle
        p = world.player
        d = self.player_distance(world)
        sees = d <= self.follow and self.can_see_player(world)
        if sees:
            self.aggro = True
            self.lost_sight_ticks = 0
        elif self.aggro:
            self.lost_sight_ticks += 1
            if self.lost_sight_ticks > 60:
                self.aggro = False
        if not self.aggro:
            self.state, self.timer = "idle", 0
            self.idle(world)
            return
        if self.age % self.hover_redraw == 0:
            self.hover = world.rng.stream("mobs").uniform(self.hover_lo, self.hover_hi)
        ty = p.y + self.hover
        if d > self.standoff:
            self.steer(world, p.x, ty, p.z)
        else:
            self.steer(world, self.x, ty, self.z, self.speed * 0.5)
        self.try_melee(world)
        if self.state == "idle":
            if sees:
                self.state, self.timer = "charging", cyc["charge"]
                world.play_sound("subtitles.entity.blaze.burn", self.dim, self.pos)
        elif self.state == "charging":
            self.timer -= 1
            if not sees:
                self.state, self.timer = "idle", 0
            elif self.timer <= 0:
                self.state, self.shots, self.timer = "firing", 0, 0
        elif self.state == "firing":
            self.timer -= 1
            if self.timer <= 0:
                if sees:
                    world.play_sound("subtitles.entity.blaze.shoot", self.dim, self.pos)
                    world.shoot_at_player(self, "small_fireball", speed=float(world.rules.projectiles["small_fireball"]["speed"]), damage=world.rules.num("blaze.fireball_damage_easy"), inaccuracy_deg=2.0, gravity=0.0)
                self.shots += 1
                self.timer = cyc["spacing"]
                if self.shots >= cyc["fireballs"]:
                    self.state, self.timer = "rest", cyc["rest"]
        elif self.state == "rest":
            self.timer -= 1
            if self.timer <= 0:
                self.state = "idle"

    def drops(self, world: "SimWorld") -> list[SimStack]:
        out = super().drops(world)
        if self.killed_by_player or world.rules.value("blaze.rods_require_player_or_wolf_kill") is not True:
            if world.rng.stream("loot").random() < world.rules.num("blaze.rod_drop_chance"):
                out.append(SimStack("minecraft:blaze_rod", 1))
        return out


def barter_stack(entry: str, count: int) -> SimStack:
    """Map a 1.16.1 barter-table entry name to the item stack it yields."""
    special = {
        "enchanted_book_soul_speed": ("minecraft:enchanted_book", "soul_speed"),
        "iron_boots_soul_speed": ("minecraft:iron_boots", "soul_speed"),
        "splash_potion_fire_resistance": ("minecraft:splash_potion", "fire_resistance"),
        "potion_fire_resistance": ("minecraft:potion", "fire_resistance"),
    }
    if entry in special:
        item, variant = special[entry]
        return SimStack(item, count, variant)
    return SimStack(f"minecraft:{entry}", count)


class Piglin(Mob):
    hostile = False

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.never_barter = False
        self.admiring = 0
        self.holding: SimStack | None = None
        self.home: tuple[float, float] | None = None

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        t = super().tags(world)
        return t + (("admiring",) if self.admiring > 0 else ())

    def melee_damage(self, world: "SimWorld") -> tuple[float, bool]:
        return world.rules.num("piglin.sword_damage_easy"), True

    def _neutral(self, world: "SimWorld") -> bool:
        if self.angry_ticks > 0 or self.aggro:
            return False
        if world.rules.value("piglin.gold_armour_neutral") is True and world.player.inventory.wears(GOLD_ARMOUR_ITEMS):
            return True
        return False

    def anger(self, world: "SimWorld", reason: str) -> None:
        if self.baby:
            return
        first = self.angry_ticks <= 0
        self.angry_ticks = int(world.rules.mob_motion["piglin_anger_ticks"])
        self.aggro = True
        if first:
            self.play(world, "angry")
            world.record("piglin_angered", id=self.id, reason=reason)

    def targeting(self, world: "SimWorld") -> bool:
        return self.angry_ticks > 0 or (self.aggro and not self._neutral(world))

    def on_hurt_by_player(self, world: "SimWorld") -> None:
        if world.rules.value("piglin.hit_stops_bartering") is True:
            self.never_barter = True
        self.anger(world, "hit")

    def ai(self, world: "SimWorld") -> None:
        p = world.player
        if self.admiring > 0:
            self.vx = self.vz = 0.0
            self.admiring -= 1
            if self.admiring == 0:
                self._finish_barter(world)
            return
        if not self.baby and self.angry_ticks <= 0:
            self.aggro = False
        hostile_now = not self.baby and p.alive and p.dim is self.dim and not self._neutral(world)
        if hostile_now and (self.angry_ticks > 0 or self.notices_player(world)):
            self.aggro = True
            self.steer(world, p.x, p.y, p.z, keep=0.6)
            self.try_melee(world)
            return
        if not self.never_barter and self.holding is None:
            gold = self._nearest_gold(world)
            if gold is not None:
                if gold.distance_to(self.x, self.y, self.z) <= float(world.rules.mob_motion["piglin_pickup_radius"]):
                    self._pick_up(world, gold)
                else:
                    self.steer(world, gold.x, gold.y, gold.z, keep=0.3)
                return
        if self.home is not None and math.hypot(self.home[0] - self.x, self.home[1] - self.z) > 10:
            self.steer(world, self.home[0], self.y, self.home[1], self.speed * 0.6)
            return
        self.idle(world)

    def _nearest_gold(self, world: "SimWorld") -> ItemEntity | None:
        r = float(world.rules.mob_motion["piglin_notice_gold_radius"])
        best: ItemEntity | None = None
        bd = math.inf
        store = world.store(self.dim)
        for e in world.entities_near(self.dim, self.pos, r):
            if isinstance(e, ItemEntity) and not e.removed and e.stack.item == "minecraft:gold_ingot" and e.pickup_delay <= 0:
                d = e.distance_to(self.x, self.y, self.z)
                if d < bd and line_of_sight(store, self.eye(), (e.x, e.y + 0.2, e.z)):
                    best, bd = e, d
        return best

    def _pick_up(self, world: "SimWorld", item: ItemEntity) -> None:
        item.stack.count -= 1
        if item.stack.count <= 0:
            item.remove(world)
        self.holding = SimStack("minecraft:gold_ingot", 1)
        world.record("piglin_took_gold", id=self.id, baby=self.baby)
        if self.baby:
            return  # babies keep the gold and never return anything
        self.admiring = world.rules.barter_examine_ticks
        world.play_sound("subtitles.entity.piglin.admiring_item", self.dim, self.pos)

    def _finish_barter(self, world: "SimWorld") -> None:
        self.holding = None
        st = world.barter_draw()
        p = world.player
        if p.dim is self.dim and p.alive and self.distance_to(p.x, p.y, p.z) < 16:
            tx, tz = p.x, p.z
        else:
            tx, tz = self.x + math.cos(math.radians(self.yaw + 90)), self.z + math.sin(math.radians(self.yaw + 90))
        dx, dz = tx - self.x, tz - self.z
        d = math.hypot(dx, dz) or 1.0
        reach = min(d, float(world.rules.mob_motion["piglin_throw_distance"]))
        world.throw_item(self.dim, self.eye(), st, (dx / d, dz / d), reach)
        world.record("barter", id=self.id, item=st.item, variant=st.variant, count=st.count)


class ZombifiedPiglin(Mob):
    hostile = False

    def ai(self, world: "SimWorld") -> None:
        if self.angry_ticks > 0 and world.player.alive and world.player.dim is self.dim:
            p = world.player
            self.steer(world, p.x, p.y, p.z, keep=0.6)
            self.try_melee(world)
        else:
            self.aggro = False
            self.idle(world)

    def on_hurt_by_player(self, world: "SimWorld") -> None:
        ticks = int(world.rules.mob_motion["piglin_anger_ticks"])
        if world.rules.value("zombified_piglin.group_anger") is True:
            for e in world.entities_near(self.dim, self.pos, 33.0):
                if isinstance(e, ZombifiedPiglin) and abs(e.y - self.y) <= 11:
                    if e.angry_ticks <= 0:
                        e.play(world, "angry")
                    e.angry_ticks = ticks
                    e.aggro = True
        if self.angry_ticks <= 0:
            self.play(world, "angry")
        self.angry_ticks = ticks
        self.aggro = True

    def targeting(self, world: "SimWorld") -> bool:
        return self.angry_ticks > 0


class Hoglin(Mob):
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.retreating = False

    def ai(self, world: "SimWorld") -> None:
        repel = world.rules.num("hoglin.avoids_warped_fungus_blocks")
        src = world.nearest_hoglin_repellent(self.dim, self.pos, repel)
        if src is not None:
            if not self.retreating:
                self.play(world, "retreat")
            self.retreating = True
            self.aggro = False
            self.steer(world, 2 * self.x - src[0], self.y, 2 * self.z - src[2])
            return
        self.retreating = False
        was = self.aggro
        super().ai(world)
        if self.aggro and not was:
            self.play(world, "angry")

    def ambient_slot(self, world: "SimWorld") -> str:
        return "retreat" if self.retreating else super().ambient_slot(world)

    def on_melee_hit(self, world: "SimWorld", lost: float) -> None:
        self.play(world, "attack")
        world.player.vy = max(world.player.vy, 0.5)  # hoglins launch upward even through a shield


class WitherSkeleton(Mob):
    def on_melee_hit(self, world: "SimWorld", lost: float) -> None:
        if lost > 0:
            world.player.add_effect("wither", int(world.rules.effects["wither_skeleton_wither_ticks"]), 0)


class MagmaCube(Mob):
    """Sizes 1/2/4; no pathfinding: waits ``jump_delay_ticks`` on the ground, then jumps toward the
    player (or a random heading) with the squish sound, squishes again on landing. Contact
    damage follows Slime.dealDamage from Player.touch: the cube's box meets the player's box
    inflated by ``touch_inflate``, the feet are within ``0.6 x size`` and it can see the player
    (so a two-high wall stops it even when the boxes touch). Splits on death."""

    def __init__(self, world: "SimWorld", kind: str, dim: Dimension, x: float, y: float, z: float, *, size: int | None = None, **kw: Any) -> None:
        super().__init__(world, kind, dim, x, y, z, **kw)
        st = self.stats
        sizes = [int(v) for v in st["sizes"]]
        self.size = int(size) if size is not None else max(sizes)
        if self.size not in sizes:
            raise ValueError(f"magma cube size must be one of {sizes}")
        unit = float(st["size_unit_box"])
        self.width = self.height = unit * self.size
        self.max_health = self.health = float(self.size * self.size)
        self.normal_damage = float(st["damage_base"]) + self.size
        self.armor = float(st["armor_per_size"]) * self.size
        self.speed = 0.0
        self.jump_timer = self._jump_delay(world)

    def eye(self) -> tuple[float, float, float]:
        return (self.x, self.y + self.height * 0.625, self.z)

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        return super().tags(world) + (f"size:{self.size}",)

    def _jump_delay(self, world: "SimWorld") -> int:
        lo, hi = self.stats["jump_delay_ticks"]
        return world.rng.stream("mobs").randint(int(lo), int(hi))

    def ai(self, world: "SimWorld") -> None:
        p = world.player
        target = self.notices_player(world)
        if target:
            self.aggro = True
        if self.on_ground:
            self.vx = self.vz = 0.0
            self.jump_timer -= 1
            if self.jump_timer <= 0:
                self.jump_timer = self._jump_delay(world)
                if target:
                    dx, dz = p.x - self.x, p.z - self.z
                else:
                    a = world.rng.stream("mobs").random() * 2 * math.pi
                    dx, dz = math.cos(a), math.sin(a)
                n = math.hypot(dx, dz) or 1.0
                st = self.stats
                sp = float(st["jump_speed_bpt"][str(self.size)])
                self.vx, self.vz = dx / n * sp, dz / n * sp
                self.vy = float(st["jump_velocity_base"]) + float(st["jump_velocity_per_size"]) * self.size
                self.yaw = math.degrees(math.atan2(-dx, dz))
                self.on_ground = False
                self.play(world, "jump")
        self.try_contact(world)

    def physics(self, world: "SimWorld", *, step: float = 0.6) -> None:
        super().physics(world, step=0.0)
        if self.on_ground and self.vy == 0.0:
            self.vx = self.vz = 0.0

    def on_land(self, world: "SimWorld", fall_distance: float) -> None:
        self.play(world, "land")

    def try_contact(self, world: "SimWorld") -> bool:
        p = world.player
        if not p.alive or p.dim is not self.dim or self.attack_cd > 0:
            return False
        ih, iv = (float(v) for v in self.stats["touch_inflate"])
        if not p.box().inflate(ih, iv, ih).intersects(self.box()):
            return False
        if self.distance_to(p.x, p.y, p.z) >= float(self.stats["contact_radius_per_size"]) * self.size:
            return False
        if not self.can_see_player(world):
            return False
        self.attack_cd = self.attack_interval
        hurt_player(world, self.normal_damage, DamageKind.MELEE, source_pos=self.center(), source=self.kind)
        return True

    def die(self, world: "SimWorld") -> None:
        if self.removed:
            return
        super().die(world)
        if self.size > 1:
            lo, hi = self.stats["split_count"]
            rng = world.rng.stream("mobs")
            n = rng.randint(int(lo), int(hi))
            half = self.size // 2
            for k in range(n):
                ox = ((k % 2) - 0.5) * self.size / 4.0
                oz = ((k // 2) - 0.5) * self.size / 4.0
                child = world.spawn_mob("magma_cube", self.dim, (self.x + ox, self.y + 0.5, self.z + oz), reason="split", size=half, persistent=self.persistent)
                child.aggro = self.aggro


class Ghast(Mob):
    flying = True

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.shoot_cd = 40

    def ai(self, world: "SimWorld") -> None:
        if self.shoot_cd > 0:
            self.shoot_cd -= 1
        p = world.player
        if p.alive and p.dim is self.dim and math.hypot(p.x - self.x, p.z - self.z) <= self.follow and self.can_see_player(world):
            self.aggro = True
            pref = float(world.rules.mob_motion["ghast_preferred_range"])
            d = self.player_distance(world)
            if d < pref:
                self.steer(world, 2 * self.x - p.x, self.y, 2 * self.z - p.z, self.speed * 0.5)
            else:
                self.vx = self.vy = self.vz = 0.0
            if self.shoot_cd <= 0:
                self.shoot_cd = world.rules.ticks(world.rules.num("ghast.fireball_interval_s"))
                world.play_sound("subtitles.entity.ghast.shoot", self.dim, self.pos)
                world.shoot_at_player(self, "ghast_fireball", speed=float(world.rules.projectiles["ghast_fireball"]["speed"]), damage=world.rules.num("ghast.direct_damage_easy"), inaccuracy_deg=1.0, gravity=0.0)
        else:
            self.aggro = False
            self.idle(world)


class Silverfish(Mob):
    def on_survived_hit(self, world: "SimWorld", by_player: bool) -> None:
        if by_player:
            n = int(world.rules.mob_motion["silverfish_call_for_help"])
            for k in range(n):
                world.spawn_mob("silverfish", self.dim, (self.x + (k - n / 2) * 0.7, self.y, self.z + 0.7), reason="call_for_help")


class IronGolem(Mob):
    hostile = False

    def melee_damage(self, world: "SimWorld") -> tuple[float, bool]:
        return world.rng.stream("combat").uniform(7.5, 21.5), False

    def can_reach_player(self, world: "SimWorld") -> bool:
        p = world.player
        if p.y - self.y >= world.rules.num("golem.cannot_attack_above"):
            return False
        return super().can_reach_player(world)

    def ai(self, world: "SimWorld") -> None:
        if self.angry_ticks > 0 and world.player.alive and world.player.dim is self.dim:
            p = world.player
            self.steer(world, p.x, p.y, p.z, keep=0.6)
            self.try_melee(world)
        else:
            self.aggro = False
            self.idle(world)

    def on_hurt_by_player(self, world: "SimWorld") -> None:
        self.aggro = True
        self.angry_ticks = int(world.rules.mob_motion["golem_anger_ticks"])

    def drops(self, world: "SimWorld") -> list[SimStack]:
        out = super().drops(world)
        lo, hi = world.rules.value("golem.iron_drop_range")
        out.append(SimStack("minecraft:iron_ingot", world.rng.stream("loot").randint(int(lo), int(hi))))
        return out


class Animal(Mob):
    hostile = False

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.flee = 0

    def ai(self, world: "SimWorld") -> None:
        if self.flee > 0:
            self.flee -= 1
            p = world.player
            self.steer(world, 2 * self.x - p.x, self.y, 2 * self.z - p.z, self.speed * 2)
            return
        self.idle(world)

    def on_hurt_by_player(self, world: "SimWorld") -> None:
        self.flee = 60

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        return ("baby",) if self.baby else ()


MOB_CLASSES: dict[str, type[Mob]] = {
    "zombie": Zombie,
    "husk": Husk,
    "skeleton": Skeleton,
    "stray": Stray,
    "spider": Spider,
    "creeper": Creeper,
    "enderman": Enderman,
    "blaze": Blaze,
    "piglin": Piglin,
    "zombified_piglin": ZombifiedPiglin,
    "hoglin": Hoglin,
    "wither_skeleton": WitherSkeleton,
    "ghast": Ghast,
    "silverfish": Silverfish,
    "magma_cube": MagmaCube,
    "iron_golem": IronGolem,
    "cow": Animal,
    "pig": Animal,
    "sheep": Animal,
    "chicken": Animal,
}


def make_mob(world: "SimWorld", kind: str, dim: Dimension, pos: tuple[float, float, float], **kw: Any) -> Mob:
    cls = MOB_CLASSES.get(kind)
    if cls is None:
        raise KeyError(f"unknown sim mob {kind!r}")
    return cls(world, kind, dim, pos[0], pos[1], pos[2], **kw)
