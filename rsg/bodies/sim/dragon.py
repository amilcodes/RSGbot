"""The ender dragon perch model and end crystals.

Phases: ``circling`` -> (path end) -> ``landing`` -> ``perched`` -> ``takeoff`` ->
``circling`` ... -> ``dying`` -> ``dead``.

* At the end of every flight path (``sim.dragon.path_ticks``) the dragon perches with the
  core-fact probability ``dragon.perch_probability`` = 1/(3 + c), c = crystals alive.
* Crystals within ``dragon.crystal_heal.range_blocks`` heal it by
  ``hp_per_half_second`` every 10 ticks; destroying the healing crystal costs it 10 HP.
* A perched dragon takes full melee damage to the head (``dragon.head_melee_full_damage``),
  ignores arrows (``dragon.immunities.arrows_while_perched``) and critical hits, and takes
  off after more than ``dragon.sitting_takeoff_damage`` damage in one perch.
* The first perch runs a vision check (player in the End, within range, line of sight).
  With ``dragon.first_vision_check_reused`` the result is reused: a hidden first perch makes
  every later perch end after ``sim.dragon.hidden_perch_ticks`` (5 s).
* While perched and the player is within ``breath_range_blocks`` of the fountain it
  breathes clouds (``dragon.breath_damage_per_second``, magic). Destroying a crystal
  draws a fireball that leaves a cloud where the shooter stood.
* Flying contact: head ``dragon.contact_damage_easy.head``, wings ``.wings``, with a launch.
* Death: ``dragon.death_animation_ticks`` later the exit portal opens in the fountain.
"""

import math
from typing import TYPE_CHECKING, Any

from rsg.core.units import Dimension

from .damage import DamageKind, hurt_player
from .entities import AreaCloud, Entity
from .physics import AABB, line_of_sight

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["DRAGON_IMMUNE", "Dragon", "EndCrystal"]

# 1.16.1 #minecraft:dragon_immune: the blocks EnderDragon.checkWalls leaves standing
DRAGON_IMMUNE = frozenset(
    "minecraft:" + n
    for n in (
        "barrier", "bedrock", "end_portal", "end_portal_frame", "end_gateway", "command_block", "repeating_command_block",
        "chain_command_block", "structure_block", "jigsaw", "moving_piston", "obsidian", "crying_obsidian", "end_stone",
        "iron_bars", "respawn_anchor",
    )
)


class EndCrystal(Entity):
    kind = "end_crystal"
    width = 2.0
    height = 2.0
    category = "misc"
    gravity = 0.0

    def __init__(self, dim: Dimension, x: float, y: float, z: float, *, caged: bool = False, pillar: int = -1) -> None:
        super().__init__(dim, x, y, z)
        self.caged = caged
        self.pillar = pillar

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        return ("caged",) if self.caged else ()

    def tick(self, world: "SimWorld") -> None:
        self.age += 1

    def destroy(self, world: "SimWorld", *, by_player: bool, cause: str) -> None:
        if self.removed:
            return
        dragon = world.dragon
        was_healing = dragon is not None and dragon._healing_crystal(world) is self
        self.remove(world)
        center = (self.x, self.y, self.z)
        world.record("crystal_destroyed", id=self.id, pillar=self.pillar, by_player=by_player, cause=cause, was_healing=was_healing)
        if dragon is not None and dragon.phase not in ("dying", "dead"):
            dragon.on_crystal_destroyed(world, self, by_player, was_healing=was_healing)
        world.explode(self.dim, center, world.rules.explosion_powers["end_crystal"], source="end_crystal", exclude_entity=self.id)

    def hurt(self, world: "SimWorld", amount: float, kind: DamageKind, *, by_player: bool = False, source_pos: Any = None) -> bool:
        self.destroy(world, by_player=by_player, cause=kind.value)
        return True

    def hurt_by_explosion(self, world: "SimWorld", raw: float, source: str, center: tuple[float, float, float]) -> None:
        self.destroy(world, by_player=False, cause="explosion")


class Dragon(Entity):
    kind = "ender_dragon"
    category = "monster"
    gravity = 0.0

    def __init__(self, world: "SimWorld", fountain: tuple[int, int, int]) -> None:
        fx, fy, fz = fountain
        p = world.rules.dragon
        self.cfg = p
        self.fountain = (fx + 0.5, float(fy), fz + 0.5)
        r = float(p["circle_radius"])
        ylo, yhi = p["flight_y"]
        super().__init__(Dimension.END, fx + r, (ylo + yhi) / 2.0, fz + 0.5)
        bw, bh = p["body_size"]
        self.width, self.height = float(bw), float(bh)
        self.max_health = world.rules.num("dragon.health")
        self.health = self.max_health
        self.phase = "circling"
        self.phase_ticks = 0
        self.angle = 0.0
        self.path_ticks = 0
        self.flight_y = float((ylo + yhi) / 2.0)
        self.facing = (1.0, 0.0)  # horizontal unit vector the head points along
        self.perch_damage = 0.0
        self.perch_len = int(p["perch_ticks"])
        self.first_vision: bool | None = None
        self.perches = 0
        self.path_ends = 0
        self.land_from = (self.x, self.y, self.z)
        self.pending_fireballs: list[tuple[int, tuple[float, float, float]]] = []
        self.next_breath = 0
        self.death_ticks = 0
        self.heal_cd = 0

    # -- geometry -----------------------------------------------------------------------------------------------------
    def head_pos(self) -> tuple[float, float, float]:
        off = float(self.cfg["head_offset"])
        hh = float(self.cfg["head_height"])
        return (self.x + self.facing[0] * off, self.y + hh, self.z + self.facing[1] * off)

    def head_box(self) -> AABB:
        hx, hy, hz = self.head_pos()
        s = float(self.cfg["head_size"]) / 2.0
        return AABB(hx - s, hy - s, hz - s, hx + s, hy + s, hz + s)

    def box(self) -> AABB:
        return AABB(self.x - self.width / 2, self.y, self.z - self.width / 2, self.x + self.width / 2, self.y + self.height, self.z + self.width / 2)

    def hit_boxes(self, world: "SimWorld") -> list[AABB]:
        return [self.head_box(), self.box()]

    def tags(self, world: "SimWorld") -> tuple[str, ...]:
        t = []
        if self.phase == "perched":
            t.append("perched")
        if self.phase in ("dying", "dead"):
            t.append("dying")
        return tuple(t)

    @property
    def perched(self) -> bool:
        return self.phase == "perched"

    def crystals(self, world: "SimWorld") -> list[EndCrystal]:
        return [e for e in world.entities.values() if isinstance(e, EndCrystal) and not e.removed]

    # -- damage -----------------------------------------------------------------------------------------------------
    def hurt_part(self, world: "SimWorld", amount: float, kind: DamageKind, *, head: bool, by_player: bool) -> float:
        if self.phase in ("dying", "dead") or amount <= 0:
            return 0.0
        if kind is DamageKind.PROJECTILE and self.perched:
            imm = world.rules.value("dragon.immunities")
            if isinstance(imm, dict) and imm.get("arrows_while_perched"):
                return 0.0
        if kind is DamageKind.MELEE and head and world.rules.value("dragon.head_melee_full_damage") is True:
            dmg = amount
        elif head:
            dmg = amount
        else:
            # 1.16.1 EnderDragon.hurt(part, ...): a body part takes amount / 4 + min(amount, 1)
            dmg = amount / float(self.cfg["body_part_divisor"]) + min(amount, 1.0)
        dmg = min(dmg, self.health)
        self.health -= dmg
        if self.perched:
            self.perch_damage += dmg
        world.record("dragon_hurt", amount=round(dmg, 3), kind=kind.value, head=head, by_player=by_player, health=round(self.health, 3), phase=self.phase)
        if self.health <= 0:
            self.phase = "dying"
            self.phase_ticks = 0
            world.record("dragon_dying")
            world.play_sound("subtitles.entity.ender_dragon.death", self.dim, self.pos)
        elif self.perched and self.perch_damage > world.rules.num("dragon.sitting_takeoff_damage"):
            self._takeoff(world, "damage")
        return dmg

    def hurt(self, world: "SimWorld", amount: float, kind: DamageKind, *, by_player: bool = False, source_pos: Any = None) -> bool:
        head = False
        if source_pos is not None:
            hx, hy, hz = self.head_pos()
            head = math.dist(source_pos, (hx, hy, hz)) <= math.dist(source_pos, self.center()) + 0.5
        self.hurt_part(world, amount, kind, head=head, by_player=by_player)
        return self.phase in ("dying", "dead")

    def hurt_by_explosion(self, world: "SimWorld", raw: float, source: str, center: tuple[float, float, float]) -> None:
        if source == "end_crystal":
            return
        hx, hy, hz = self.head_pos()
        head = math.dist(center, (hx, hy, hz)) <= math.dist(center, self.center())
        if source == "bed" and self.perched:
            # dragon.bed_damage_perched is untested: the conservative value (0) applies until
            # it is validated or overridden, so a bed plan never passes on the sim alone
            fixed = world.rules.dragon_bed_damage_perched()
            if fixed is not None:
                if fixed <= 0:
                    world.record("dragon_hurt", amount=0.0, kind=DamageKind.EXPLOSION.value, head=head, by_player=False, health=round(self.health, 3), phase=self.phase, conservative="dragon.bed_damage_perched")
                    return
                self.hurt_part(world, fixed, DamageKind.EXPLOSION, head=True, by_player=False)
                return
        self.hurt_part(world, raw, DamageKind.EXPLOSION, head=head, by_player=False)

    def on_crystal_destroyed(self, world: "SimWorld", crystal: EndCrystal, by_player: bool, *, was_healing: bool = False) -> None:
        if was_healing:
            # destroying the crystal that is healing the dragon costs it 10 HP through the head
            # (full, not the body-part rule): sim.dragon.healing_crystal_destroyed_damage
            self.hurt_part(world, float(self.cfg["healing_crystal_destroyed_damage"]), DamageKind.EXPLOSION, head=True, by_player=by_player)
        if by_player and world.player.dim is Dimension.END:
            p = world.player
            self.pending_fireballs.append((world.tick + int(self.cfg["fireball_delay_ticks"]), (p.x, p.y, p.z)))

    def _healing_crystal(self, world: "SimWorld") -> EndCrystal | None:
        _, rng = world.rules.dragon_crystal_heal
        best, bd = None, math.inf
        for c in self.crystals(world):
            if c.id and not c.removed:
                d = math.dist((c.x, c.y, c.z), self.center())
                if d <= rng and d < bd:
                    best, bd = c, d
        return best

    # -- behaviour ----------------------------------------------------------------------------------------------------
    def _vision(self, world: "SimWorld") -> bool:
        p = world.player
        if not p.alive or p.dim is not Dimension.END:
            return False
        if math.dist(p.eye(), self.head_pos()) > float(self.cfg["vision_range"]):
            return False
        return line_of_sight(world.store(Dimension.END), self.head_pos(), p.eye())

    def _takeoff(self, world: "SimWorld", reason: str) -> None:
        self.phase = "takeoff"
        self.phase_ticks = 0
        world.record("dragon_takeoff", reason=reason, perch_damage=round(self.perch_damage, 3))
        world.play_sound("subtitles.entity.ender_dragon.flap", self.dim, self.pos)

    def tick(self, world: "SimWorld") -> None:
        self.age += 1
        self.phase_ticks += 1
        cfg = self.cfg
        fx, fy, fz = self.fountain
        # healing
        if self.phase not in ("dying", "dead"):
            self.heal_cd -= 1
            if self.heal_cd <= 0:
                self.heal_cd = 10
                hp, _ = world.rules.dragon_crystal_heal
                if self._healing_crystal(world) is not None and self.health < self.max_health:
                    self.health = min(self.max_health, self.health + hp)
        # scheduled fireballs
        for due, pos in list(self.pending_fireballs):
            if world.tick >= due:
                self.pending_fireballs.remove((due, pos))
                world.spawn(AreaCloud(Dimension.END, pos[0], pos[1], pos[2], float(cfg["breath_radius"]), int(cfg["fireball_cloud_duration_ticks"]), world.rules.num("dragon.breath_damage_per_second")))
                world.play_sound("subtitles.entity.ender_dragon.shoot", self.dim, pos)
        if self.phase == "circling":
            r = float(cfg["circle_radius"])
            self.angle += (2 * math.pi) / max(1, int(cfg["path_ticks"]) * 2)
            self.x, self.z = fx + math.cos(self.angle) * r, fz + math.sin(self.angle) * r
            self.y = self.flight_y
            self.facing = (-math.sin(self.angle), math.cos(self.angle))
            self.path_ticks += 1
            if self.path_ticks >= int(cfg["path_ticks"]):
                self.path_ticks = 0
                if self.end_path(world):
                    self.phase = "landing"
                    self.phase_ticks = 0
                    self.land_from = (self.x, self.y, self.z)
            self._contact(world)
        elif self.phase == "landing":
            n = int(cfg["landing_ticks"])
            t = min(1.0, self.phase_ticks / n)
            tx, ty, tz = fx, fy + 1.0, fz
            self.x = self.land_from[0] + (tx - self.land_from[0]) * t
            self.y = self.land_from[1] + (ty - self.land_from[1]) * t
            self.z = self.land_from[2] + (tz - self.land_from[2]) * t
            self._contact(world)
            if t >= 1.0:
                self._land(world)
        elif self.phase == "perched":
            if self.phase_ticks >= self.perch_len:
                self._takeoff(world, "timeout")
            else:
                self._breath(world)
                self._break_blocks(world)
        elif self.phase == "takeoff":
            self.y += 0.4
            if self.y >= self.flight_y:
                self.phase = "circling"
                self.phase_ticks = 0
                self.path_ticks = 0
                self.angle = math.atan2(self.z - fz, self.x - fx)
        elif self.phase == "dying":
            self.y += 0.05
            if self.phase_ticks >= int(world.rules.num("dragon.death_animation_ticks")):
                self.phase = "dead"
                world.on_dragon_dead(self)
                self.remove(world)

    def end_path(self, world: "SimWorld") -> bool:
        """One flight-path end: perch with probability ``dragon.perch_probability`` (1/(3+c))."""
        self.path_ends += 1
        c = len(self.crystals(world))
        p = world.rules.perch_probability(c)
        perch = world.rng.stream("dragon").random() < p
        world.record("dragon_path_end", crystals=c, p=round(p, 6), perch=perch)
        return perch

    def _land(self, world: "SimWorld") -> None:
        self.phase = "perched"
        self.phase_ticks = 0
        self.perch_damage = 0.0
        self.perches += 1
        p = world.player
        if p.dim is Dimension.END and p.alive:
            dx, dz = p.x - self.x, p.z - self.z
            d = math.hypot(dx, dz)
            self.facing = (dx / d, dz / d) if d > 1e-6 else (1.0, 0.0)
        reuse = world.rules.value("dragon.first_vision_check_reused") is True
        if self.first_vision is None or not reuse:
            seen = self._vision(world)
            if self.first_vision is None:
                self.first_vision = seen
                world.record("dragon_first_vision", seen=seen)
            visible = seen if not reuse else self.first_vision
        else:
            visible = self.first_vision
        self.perch_len = int(self.cfg["perch_ticks"]) if visible else int(self.cfg["hidden_perch_ticks"])
        self.next_breath = int(self.cfg["breath_first_ticks"])
        world.record("dragon_perched", perch=self.perches, ticks=self.perch_len, visible=visible)
        world.play_sound("subtitles.entity.ender_dragon.growl", self.dim, self.pos)

    def _breath(self, world: "SimWorld") -> None:
        cfg = self.cfg
        if self.phase_ticks < self.next_breath:
            return
        self.next_breath = self.phase_ticks + int(cfg["breath_interval_ticks"])
        p = world.player
        fx, fy, fz = self.fountain
        if not (p.alive and p.dim is Dimension.END and math.hypot(p.x - fx, p.z - fz) <= float(cfg["breath_range_blocks"])):
            return
        hx, hy, hz = self.head_pos()
        cx, cz = hx + self.facing[0] * 2.0, hz + self.facing[1] * 2.0
        cy = float(world.store(Dimension.END).surface_y(math.floor(cx), math.floor(cz)))
        world.spawn(AreaCloud(Dimension.END, cx, cy, cz, float(cfg["breath_radius"]), int(cfg["breath_duration_ticks"]), world.rules.num("dragon.breath_damage_per_second")))
        world.play_sound("subtitles.entity.ender_dragon.shoot", self.dim, (cx, cy, cz))

    def _break_blocks(self, world: "SimWorld") -> None:
        """1.16.1 EnderDragon.checkWalls, each tick: every block its head, neck and body boxes touch (floor of each edge,
        both ends included) is removed without drops, except air, fire and #dragon_immune; a bed goes whole, unexploded.
        Live 2026-11-07 END-51: perched low, its head took 7 beds off the floating S spot one by one, "Block placed" then
        "Block broken", the dragon at 200. The sim checks the perched head only (its body box is the whole entity's)."""
        b = self.head_box()
        st = world.store(self.dim)
        for x in range(math.floor(b.minx), math.floor(b.maxx) + 1):
            for y in range(math.floor(b.miny), math.floor(b.maxy) + 1):
                for z in range(math.floor(b.minz), math.floor(b.maxz) + 1):
                    name = world.block_name(self.dim, x, y, z)
                    if name in ("minecraft:air", "minecraft:fire") or name in DRAGON_IMMUNE:
                        continue
                    parts = world.bed_parts(self.dim, x, y, z)
                    for c in parts or ((x, y, z),):
                        st.set(c[0], c[1], c[2], 0)
                        st.remove_entity(*c)
                    world.record("block_removed", dim=self.dim.value, pos=(x, y, z), block=name, cause="dragon", by_player=False, drops=[])

    def _contact(self, world: "SimWorld") -> None:
        p = world.player
        if not p.alive or p.dim is not Dimension.END:
            return
        dmg = world.rules.dragon_contact_easy
        cr = float(self.cfg["contact_radius"])
        hx, hy, hz = self.head_pos()
        up = float(self.cfg["knockback_up"])
        if math.dist(p.center(), (hx, hy, hz)) <= cr:
            if hurt_player(world, dmg["head"], DamageKind.DRAGON, source_pos=(hx, hy, hz), source="ender_dragon", already_scaled=True) > 0:
                self._launch(p, up)
        elif self.box().inflate(1.0).intersects(p.box()):
            if hurt_player(world, dmg["wings"], DamageKind.DRAGON, source_pos=self.center(), source="ender_dragon", already_scaled=True) > 0:
                self._launch(p, up)

    def _launch(self, p: Any, up: float) -> None:
        dx, dz = p.x - self.x, p.z - self.z
        d = math.hypot(dx, dz) or 1.0
        p.vx += dx / d * 0.8
        p.vz += dz / d * 0.8
        p.vy = max(p.vy, up)
        p.on_ground = False
