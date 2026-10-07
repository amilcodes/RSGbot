"""Damage kinds, the player/mob damage pipeline and explosions.

Pipeline for the player (``hurt_player``), in order:

1. Difficulty: melee and explosion damage given as a Normal value is scaled by the core
   fact ``difficulty.easy_mob_damage_rule``; kinds listed in
   ``difficulty.easy_does_not_reduce`` (lava, fall, fire, void, magic) never are;
   projectiles only when ``damage.projectiles_scaled_by_easy`` says so. Values that come
   from an explicit ``*_easy`` fact are passed with ``already_scaled=True``.
2. Fire resistance negates lava, fire, burning and magma, and blaze fireballs only when
   ``fire_resistance.blocks_blaze_fireball`` resolves true (conservative: false).
3. A raised shield (after the raise delay) blocks frontal melee, projectiles and the
   explosions the facts allow (creeper, ghast fireball; never beds, crystals per
   ``shield.blocks_bed_explosion`` / ``shield.blocks_crystal_explosion``).
4. Armour (the ``sim.combat`` formula) for armour-reducible kinds.
5. The 10-tick immunity window (only the excess of a larger hit lands), absorption first.

Explosions use the vanilla ray algorithm for block destruction (``sim.explosion``) and
the core ``explosion.formula`` with sampled exposure for entity damage.
"""

import math
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from rsg.core.observation import DeathCause
from rsg.core.units import Dimension

from .physics import AABB, raycast_blocks

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["DamageKind", "DEATH_CAUSE", "DEATH_KEYS", "explode", "exposure", "hurt_player"]


class DamageKind(StrEnum):
    MELEE = "melee"
    PROJECTILE = "projectile"
    EXPLOSION = "explosion"
    FALL = "fall"
    LAVA = "lava"
    FIRE = "fire"  # standing in a fire block
    ON_FIRE = "on_fire"  # burning
    MAGMA = "magma"
    DROWN = "drown"
    VOID = "void"
    STARVE = "starve"
    MAGIC = "magic"
    DRAGON_BREATH = "dragon_breath"
    DRAGON = "dragon"  # dragon contact
    SUFFOCATION = "suffocation"
    WITHER = "wither"
    PEARL = "pearl"
    GENERIC = "generic"


DEATH_CAUSE: dict[DamageKind, DeathCause] = {
    DamageKind.MELEE: DeathCause.MOB,
    DamageKind.PROJECTILE: DeathCause.MOB,
    DamageKind.EXPLOSION: DeathCause.EXPLOSION,
    DamageKind.FALL: DeathCause.FALL,
    DamageKind.PEARL: DeathCause.FALL,
    DamageKind.LAVA: DeathCause.LAVA,
    DamageKind.FIRE: DeathCause.FIRE,
    DamageKind.ON_FIRE: DeathCause.FIRE,
    DamageKind.MAGMA: DeathCause.FIRE,
    DamageKind.DROWN: DeathCause.DROWNING,
    DamageKind.VOID: DeathCause.VOID,
    DamageKind.STARVE: DeathCause.STARVATION,
    DamageKind.MAGIC: DeathCause.MAGIC,
    DamageKind.WITHER: DeathCause.MAGIC,
    DamageKind.DRAGON_BREATH: DeathCause.DRAGON,
    DamageKind.DRAGON: DeathCause.DRAGON,
    DamageKind.SUFFOCATION: DeathCause.SUFFOCATION,
    DamageKind.GENERIC: DeathCause.UNKNOWN,
}

DEATH_KEYS: dict[DamageKind, str] = {
    DamageKind.MELEE: "death.attack.mob",
    DamageKind.PROJECTILE: "death.attack.arrow",
    DamageKind.EXPLOSION: "death.attack.explosion.player",
    DamageKind.FALL: "death.attack.fall",
    DamageKind.PEARL: "death.attack.fall",
    DamageKind.LAVA: "death.attack.lava",
    DamageKind.FIRE: "death.attack.inFire",
    DamageKind.ON_FIRE: "death.attack.onFire",
    DamageKind.MAGMA: "death.attack.hotFloor",
    DamageKind.DROWN: "death.attack.drown",
    DamageKind.VOID: "death.attack.outOfWorld",
    DamageKind.STARVE: "death.attack.starve",
    DamageKind.MAGIC: "death.attack.magic",
    DamageKind.WITHER: "death.attack.wither",
    DamageKind.DRAGON_BREATH: "death.attack.dragonBreath",
    DamageKind.DRAGON: "death.attack.mob",
    DamageKind.SUFFOCATION: "death.attack.inWall",
    DamageKind.GENERIC: "death.attack.generic",
}

_ARMOR_REDUCED = {
    DamageKind.MELEE,
    DamageKind.PROJECTILE,
    DamageKind.EXPLOSION,
    DamageKind.LAVA,
    DamageKind.FIRE,
    DamageKind.MAGMA,
    DamageKind.DRAGON,
    DamageKind.GENERIC,
}
_FIRE_KINDS = {DamageKind.LAVA, DamageKind.FIRE, DamageKind.ON_FIRE, DamageKind.MAGMA}
_EASY_FACT_NAMES = {DamageKind.LAVA: "lava", DamageKind.FALL: "fall", DamageKind.PEARL: "fall", DamageKind.FIRE: "fire", DamageKind.ON_FIRE: "fire", DamageKind.MAGMA: "fire", DamageKind.VOID: "void", DamageKind.MAGIC: "magic", DamageKind.WITHER: "magic", DamageKind.DRAGON_BREATH: "magic"}
_BYPASS_IMMUNITY = {DamageKind.VOID}


def _difficulty_scaled(world: "SimWorld", amount: float, kind: DamageKind) -> float:
    r = world.rules
    name = _EASY_FACT_NAMES.get(kind)
    if name is not None and name in r.easy_unreduced:
        return amount
    if kind in (DamageKind.MELEE, DamageKind.EXPLOSION, DamageKind.DRAGON):
        return r.easy_scale(amount)
    if kind is DamageKind.PROJECTILE and r.value("damage.projectiles_scaled_by_easy") is True:
        return r.easy_scale(amount)
    return amount


def hurt_player(
    world: "SimWorld",
    amount: float,
    kind: DamageKind,
    *,
    source_pos: tuple[float, float, float] | None = None,
    source: str | None = None,
    already_scaled: bool = False,
    blockable: bool = True,
) -> float:
    """Apply damage to the player. Returns the health actually lost (0 when blocked)."""
    p = world.player
    if not p.alive or amount <= 0:
        return 0.0
    r = world.rules
    dmg = float(amount) if already_scaled else _difficulty_scaled(world, float(amount), kind)
    if p.has_effect("fire_resistance"):
        if kind in _FIRE_KINDS:
            return 0.0
        if source == "small_fireball" and r.value("fire_resistance.blocks_blaze_fireball") is True:
            return 0.0
    if blockable and source_pos is not None and p.shield_ready(world) and _shield_covers(world, kind, source, source_pos):
        if dmg >= 3:
            p.damage_shield(world, int(math.floor(dmg)))
        world.play_sound("subtitles.item.shield.block", p.dim, p.pos)
        return 0.0
    if kind in _ARMOR_REDUCED:
        armor, tough = p.inventory.armor_points()
        dmg = r.armor_reduce(dmg, armor, tough)
    if dmg <= 0:
        return 0.0
    # immunity window
    if kind not in _BYPASS_IMMUNITY and p.hurt_time > 0:
        if dmg <= p.last_hurt:
            return 0.0
        dmg, p.last_hurt = dmg - p.last_hurt, dmg
    else:
        p.last_hurt = dmg
        p.hurt_time = int(r.player["immunity_ticks"])
    if kind in _ARMOR_REDUCED:
        p.add_exhaustion(float(r.hunger["damage_taken"]))
    absorbed = min(p.absorption, dmg)
    p.absorption -= absorbed
    real = dmg - absorbed
    before = p.health
    p.health = max(0.0, p.health - real)
    p.damage_log.append((world.tick, kind.value, round(real + absorbed, 3), source))
    world.play_sound("subtitles.entity.player.hurt", p.dim, p.pos)
    if p.health <= 0:
        world.kill_player(kind, source=source)
    return before - p.health + absorbed


def _shield_covers(world: "SimWorld", kind: DamageKind, source: str | None, source_pos: tuple[float, float, float]) -> bool:
    if kind in (DamageKind.MELEE, DamageKind.PROJECTILE):
        pass
    elif kind is DamageKind.EXPLOSION:
        if source == "bed":
            if world.rules.value("shield.blocks_bed_explosion") is not True:
                return False
        elif source == "end_crystal":
            if world.rules.value("shield.blocks_crystal_explosion") is not True:
                return False
        elif source not in ("creeper", "ghast_fireball", "tnt"):
            return False
    else:
        return False
    p = world.player
    fx, fz = p.facing_vec_horizontal()
    dx, dz = source_pos[0] - p.x, source_pos[2] - p.z
    return fx * dx + fz * dz > 0.0


# --- explosions ------------------------------------------------------------------------------------------------------


def exposure(world: "SimWorld", dim: Dimension, center: tuple[float, float, float], box: AABB) -> float:
    """Fraction of sample points of ``box`` that see ``center`` without a solid block between."""
    store = world.store(dim)
    solid = store.reg.SOLID
    sx = 1.0 / ((box.maxx - box.minx) * 2.0 + 1.0)
    sy = 1.0 / ((box.maxy - box.miny) * 2.0 + 1.0)
    sz = 1.0 / ((box.maxz - box.minz) * 2.0 + 1.0)
    ox = (1.0 - math.floor(1.0 / sx) * sx) / 2.0
    oz = (1.0 - math.floor(1.0 / sz) * sz) / 2.0
    seen = total = 0
    fx = 0.0
    while fx <= 1.0:
        fy = 0.0
        while fy <= 1.0:
            fz = 0.0
            while fz <= 1.0:
                px = box.minx + (box.maxx - box.minx) * fx + ox
                py = box.miny + (box.maxy - box.miny) * fy
                pz = box.minz + (box.maxz - box.minz) * fz + oz
                d = (center[0] - px, center[1] - py, center[2] - pz)
                dist = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
                hit = raycast_blocks(store, (px, py, pz), d, max(0.0, dist - 1e-6), lambda b, m: solid[b]) if dist > 1e-6 else None
                if hit is None:
                    seen += 1
                total += 1
                fz += sz
            fy += sy
        fx += sx
    return seen / total if total else 0.0


def explode(
    world: "SimWorld",
    dim: Dimension,
    center: tuple[float, float, float],
    power: float,
    *,
    source: str,
    fire: bool = False,
    destroy_blocks: bool = True,
    exclude_entity: int | None = None,
) -> dict[str, Any]:
    """Run one explosion: entities are damaged first, then blocks break (vanilla order,
    so items spilled by broken containers survive). Returns a summary."""
    store = world.store(dim)
    reg = store.reg
    p = world.rules.explosion
    rng = world.rng.stream("explosion")
    affected: set[tuple[int, int, int]] = set()
    if destroy_blocks:
        g = int(p["ray_grid"])
        step = float(p["step"])
        att = float(p["step_attenuation"])
        roff, rfac = float(p["resistance_offset"]), float(p["resistance_factor"])
        imin, imax = float(p["intensity_min"]), float(p["intensity_max"])
        for i in range(g):
            for j in range(g):
                for k in range(g):
                    if not (i in (0, g - 1) or j in (0, g - 1) or k in (0, g - 1)):
                        continue
                    dx, dy, dz = i / (g - 1) * 2 - 1, j / (g - 1) * 2 - 1, k / (g - 1) * 2 - 1
                    n = math.sqrt(dx * dx + dy * dy + dz * dz)
                    dx, dy, dz = dx / n * step, dy / n * step, dz / n * step
                    f = power * (imin + rng.random() * (imax - imin))
                    x, y, z = center
                    while f > 0:
                        bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
                        b = store.get(bx, by, bz)
                        if b != reg.AIR:
                            f -= (reg.defs[b].blast_resistance + roff) * rfac
                            if f > 0 and not reg.defs[b].fluid:
                                affected.add((bx, by, bz))
                        x += dx
                        y += dy
                        z += dz
                        f -= att
    # entity damage
    radius = 2.0 * power
    dealt: dict[str, float] = {}
    pl = world.player
    player_distance: float | None = None
    if pl.alive and pl.dim is dim:
        d = math.dist((pl.x, pl.y, pl.z), center)
        player_distance = round(d, 3)
        if d < radius:
            ex = exposure(world, dim, center, pl.box())
            raw = world.rules.explosion_raw(power, d, ex)
            if raw > 0:
                lost = hurt_player(world, raw, DamageKind.EXPLOSION, source_pos=center, source=source)
                dealt["player"] = lost
            # 1.16.1 Explosion.explode: the push is applied whatever the damage result, so a
            # shield-blocked blast or a hit inside the immunity window still knocks back
            imp = (1.0 - d / radius) * ex
            if d > 1e-6 and imp > 0 and pl.alive:
                kx, ky, kz = (pl.x - center[0]) / d, (pl.y + 0.9 - center[1]) / d, (pl.z - center[2]) / d
                pl.vx += kx * imp
                pl.vy += ky * imp
                pl.vz += kz * imp
    item_health = float(p["item_entity_health"])
    for e in world.entities_near(dim, center, radius):
        if e.id == exclude_entity or e.removed:
            continue
        if e.kind == "item":
            # items have 5 health and take the unscaled formula damage: shielded items survive
            d = math.dist((e.x, e.y, e.z), center)
            if d >= radius:
                continue
            raw = world.rules.explosion_raw(power, d, exposure(world, dim, center, e.box()))
            if raw >= item_health:
                e.remove(world)
                st = getattr(e, "stack", None)
                world.record("item_destroyed", item=st.item if st else None, count=st.count if st else 0, cause="explosion", dim=dim.value)
            continue
        hurt = getattr(e, "hurt_by_explosion", None)
        if hurt is None:
            continue
        d = math.dist((e.x, e.y, e.z), center)
        ex = exposure(world, dim, center, e.box())
        raw = world.rules.explosion_raw(power, d, ex)
        if raw > 0:
            hurt(world, raw, source, center)
            dealt[f"{e.kind}:{e.id}"] = raw
    destroyed = []
    for (bx, by, bz) in sorted(affected):
        b = store.get(bx, by, bz)
        if b == reg.AIR or reg.defs[b].unbreakable:
            continue
        world.remove_block(dim, bx, by, bz, drop_chance=1.0 / power, cause="explosion")
        destroyed.append((bx, by, bz))
    if fire:
        fc = float(p["fire_chance"])
        for (bx, by, bz) in sorted(affected):
            if store.get(bx, by, bz) == reg.AIR and reg.SOLID[store.get(bx, by - 1, bz)] and rng.random() < fc:
                store.set(bx, by, bz, reg.FIRE)
    world.play_sound("subtitles.entity.generic.explode", dim, center)
    world.record("explosion", source=source, power=power, center=tuple(round(c, 2) for c in center), destroyed=len(destroyed), dealt=dealt, player_distance=player_distance)
    return {"destroyed": destroyed, "dealt": dealt}
