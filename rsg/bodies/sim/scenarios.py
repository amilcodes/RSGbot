"""The offline scenario library.

A scenario is a seeded builder that returns a ready :class:`~rsg.bodies.sim.world.SimWorld`
(player placed, kit given, clocks set, threats spawned) plus ground-truth acceptance
(``success`` / ``metrics``) for the module that owns the matching skill. Every scenario
varies with the seed (terrain, distances, threat placement, structure types, arrival
situation ...) while keeping the property it exists to test.

Required by docs/MODULES.md (M09): ``dusk_on_surface``, ``creeper_at_base``,
``lava_pool_portal_site``, ``booth_barter_site``, ``spawner_bunker_site``,
``stronghold_dig_site``, ``stronghold_portal_room``, ``end_arrival_gap``,
``end_arrival_buried``, ``perched_dragon``, ``death_in_nether_items``, ``death_in_lava``,
``destroyed_chest``. Extras: ``fresh_spawn`` (alias ``full_run``: a whole world from spawn
to credits), ``nether_arrival``, ``bridge_bastion``, ``warped_forest_hunt``,
``end_crystals``.

Usage::

    world = build_scenario("booth_barter_site", seed=7)
    body = build_sim_body(settings, ruleset, clock, bus, scenario=world)   # or scenario="booth_barter_site:7"
    ...
    SCENARIOS["booth_barter_site"].success(world)   # ground truth, tests only
"""

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .chunks import META_HEAD, BlockEntity
from .damage import DamageKind
from .dragon import EndCrystal
from .inventory import SimStack, new_furnace_data
from .mobs import Piglin
from .player import SpawnPoint
from .rng import hash_ints
from .seedprofile import EndArrival, NetherRegion, SeedProfile
from .structures import _bastion_plan
from .truth import SimTruthView
from .world import SimConfig, SimWorld

__all__ = ["SCENARIOS", "Scenario", "build_scenario", "list_scenarios", "parse_scenario_ref"]

Builder = Callable[[int, SimConfig, FactBase | None, dict[str, Any]], SimWorld]


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    phase: str | None
    builder: Builder
    success: Callable[[SimWorld], bool]
    metrics: Callable[[SimWorld], dict[str, Any]]
    tags: tuple[str, ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)


# --- helpers ---------------------------------------------------------------------------------------------------------


def _cfg(config: SimConfig | None, seed: int, **kw: Any) -> SimConfig:
    base = config or SimConfig()
    return base.model_copy(update={"seed": seed, **kw})


def _set(w: SimWorld, dim: Dimension, x: int, y: int, z: int, name: str, meta: int = 0) -> None:
    w.store(dim).set(x, y, z, w.blocks.id(name), meta)


def _fill(w: SimWorld, dim: Dimension, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, name: str) -> None:
    st = w.store(dim)
    bid = w.blocks.id(name)
    for x in range(min(x0, x1), max(x0, x1) + 1):
        for z in range(min(z0, z1), max(z0, z1) + 1):
            for y in range(min(y0, y1), max(y0, y1) + 1):
                st.set(x, y, z, bid)


def _arena(w: SimWorld, dim: Dimension, cx: int, cz: int, half: int, floor_y: int, floor: str, *, clear: int = 8, under: str | None = None) -> None:
    """A flat floor (top block at ``floor_y - 1``) with ``clear`` blocks of air above."""
    _fill(w, dim, cx - half, floor_y - 3, cz - half, cx + half, floor_y - 2, cz + half, under or floor)
    _fill(w, dim, cx - half, floor_y - 1, cz - half, cx + half, floor_y - 1, cz + half, floor)
    _fill(w, dim, cx - half, floor_y, cz - half, cx + half, floor_y + clear - 1, cz + half, "minecraft:air")


def _place(w: SimWorld, dim: Dimension, x: float, y: float, z: float, yaw: float = 0.0, pitch: float = 0.0) -> None:
    p = w.player
    p.dim = dim
    p.x, p.y, p.z = x, y, z
    p.yaw, p.pitch = yaw, pitch
    p.vx = p.vy = p.vz = 0.0
    p.on_ground = True
    p.fall_distance = 0.0


def _give(w: SimWorld, items: list[tuple[str, int] | tuple[str, int, str | None]]) -> None:
    inv = w.player.inventory
    for it in items:
        item, n = it[0], it[1]
        variant = it[2] if len(it) > 2 else None
        maxs = w.items.stack_size(item)
        while n > 0:
            k = min(n, maxs)
            inv.add(SimStack(item, k, variant))
            n -= k


def _wear(w: SimWorld, item: str) -> None:
    slot = w.items.get(item).armor_slot
    assert slot is not None
    w.player.inventory.armor[slot] = SimStack(item, 1)


def _bed(w: SimWorld, dim: Dimension, x: int, y: int, z: int, facing: int = 0) -> tuple[int, int, int]:
    dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[facing]
    st = w.store(dim)
    bid = w.blocks.id("minecraft:white_bed")
    st.set(x, y, z, bid, facing)
    st.set(x + dx, y, z + dz, bid, facing | META_HEAD)
    st.put_entity(BlockEntity("bed", (x, y, z), {"color": "white", "head": (x + dx, y, z + dz)}))
    return (x, y, z)


def _chest(w: SimWorld, dim: Dimension, x: int, y: int, z: int, stacks: list[SimStack]) -> None:
    _set(w, dim, x, y, z, "minecraft:chest")
    slots: list[SimStack | None] = [None] * 27
    for i, s in enumerate(stacks[:27]):
        slots[i] = s
    w.store(dim).put_entity(BlockEntity("chest", (x, y, z), {"slots": slots}))


def _ground(w: SimWorld, x: int, z: int) -> int:
    return w.store(Dimension.OVERWORLD).surface_y(x, z)


def _scenario_rng(seed: int, name: str) -> random.Random:
    return random.Random(hash_ints(seed, "scenario", name))


def _meta(w: SimWorld, name: str, **anchors: Any) -> None:
    w.scenario_name = name
    w.scenario_meta = dict(anchors)


def _nether_site(w: SimWorld, x: int, z: int) -> int:
    return max(w.nether_gen.lava_sea + 4, min(w.nether_gen.floor_at(x, z), 80))


def _ow_base(w: SimWorld, rng: random.Random, *, spare_kit: bool = True) -> dict[str, Any]:
    """Flat base at the world spawn: lit nether portal, bed clicked beside it, spare-kit chest."""
    sx, sy, sz = w.world_spawn
    cx, cz = int(math.floor(sx)), int(math.floor(sz))
    gy = _ground(w, cx, cz)
    _arena(w, Dimension.OVERWORLD, cx, cz, 7, gy, "minecraft:grass_block", clear=7, under="minecraft:dirt")
    fx, fz = cx + 2, cz
    for i in range(-1, 3):
        _set(w, Dimension.OVERWORLD, fx + i, gy - 1, fz, "minecraft:obsidian")
        _set(w, Dimension.OVERWORLD, fx + i, gy + 3, fz, "minecraft:obsidian")
    for j in range(0, 3):
        _set(w, Dimension.OVERWORLD, fx - 1, gy + j, fz, "minecraft:obsidian")
        _set(w, Dimension.OVERWORLD, fx + 2, gy + j, fz, "minecraft:obsidian")
    portal = w.try_light_portal(Dimension.OVERWORLD, fx, gy, fz)
    assert portal is not None
    bed = _bed(w, Dimension.OVERWORLD, cx - 2, gy, cz + 2, 0)
    w.player.spawn = SpawnPoint(Dimension.OVERWORLD, bed, w.tick, True)
    w.chat("block.minecraft.set_spawn")
    chest = (cx - 3, gy, cz - 2)
    if spare_kit:
        _chest(w, Dimension.OVERWORLD, *chest, [SimStack("minecraft:stone_pickaxe", 1), SimStack("minecraft:cobblestone", 32), SimStack("minecraft:bread", 6), SimStack("minecraft:white_bed", 1), SimStack("minecraft:stone_axe", 1)])
    return {"ow_portal": portal.anchor, "bed": bed, "spare_chest": chest, "floor_y": gy}


def _nether_corridor(w: SimWorld, start: tuple[int, int, int], length: int, axis_x: bool = True) -> tuple[int, int, int]:
    """Enclosed 3-wide, 3-high netherrack corridor; returns the far end (feet cell)."""
    x0, y0, z0 = start
    for k in range(-1, length + 2):
        for s in range(-2, 3):
            x, z = (x0 + k, z0 + s) if axis_x else (x0 + s, z0 + k)
            edge = abs(s) == 2
            for y in range(y0 - 1, y0 + 4):
                if y == y0 - 1 or y == y0 + 3 or edge:
                    if k >= 3 or y == y0 - 1:
                        _set(w, Dimension.NETHER, x, y, z, "minecraft:netherrack")
                elif k >= 0:
                    _set(w, Dimension.NETHER, x, y, z, "minecraft:air")
    return (x0 + length, y0, z0) if axis_x else (x0, y0, z0 + length)


# --- scenarios -------------------------------------------------------------------------------------------------------


def _fresh_spawn(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    w = SimWorld(_cfg(config, seed), facts=facts)
    _meta(w, "fresh_spawn", profile=w.profile.summary())
    return w


def _dusk_on_surface(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "dusk")
    w = SimWorld(_cfg(config, seed), facts=facts)
    dt = int(params.get("day_time", 12000 - rng.randint(0, 400)))
    w.day_time = dt
    w.igt_offset_ticks = dt
    _give(w, [("minecraft:white_bed", 1), ("minecraft:stone_pickaxe", 1), ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 32), ("minecraft:dirt", 16), ("minecraft:cooked_beef", 8), ("minecraft:crafting_table", 1)])
    monster = params.get("monster_near")
    if monster is None:
        monster = rng.random() < 0.25
    p = w.player
    zpos = None
    if monster:
        ang = rng.random() * 2 * math.pi
        zx, zz = int(math.floor(p.x + math.cos(ang) * 5)), int(math.floor(p.z + math.sin(ang) * 5))
        gy = _ground(w, zx, zz)
        _fill(w, Dimension.OVERWORLD, zx - 1, gy - 4, zz - 1, zx + 1, gy - 1, zz + 1, "minecraft:stone")
        _fill(w, Dimension.OVERWORLD, zx, gy - 3, zz, zx, gy - 1, zz, "minecraft:air")
        _set(w, Dimension.OVERWORLD, zx, gy - 1, zz, "minecraft:stone")
        _fill(w, Dimension.OVERWORLD, zx, gy - 3, zz, zx, gy - 2, zz, "minecraft:air")
        m = w.spawn_mob("zombie", Dimension.OVERWORLD, (zx + 0.5, float(gy - 3), zz + 0.5), persistent=True)
        zpos = (m.x, m.y, m.z)
    _meta(w, "dusk_on_surface", day_time=dt, deadline_tick=12523, monster_near=bool(monster), monster_pos=zpos)
    return w


def _dusk_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and (t.slept or t.enclosed())


def _creeper_at_base(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "creeper")
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    sx, _, sz = w.world_spawn
    cx, cz = int(math.floor(sx)), int(math.floor(sz))
    gy = _ground(w, cx, cz)
    _arena(w, Dimension.OVERWORLD, cx, cz, 14, gy, "minecraft:grass_block", clear=8, under="minecraft:dirt")
    _set(w, Dimension.OVERWORLD, cx + 2, gy, cz - 2, "minecraft:crafting_table")
    _set(w, Dimension.OVERWORLD, cx + 3, gy, cz - 2, "minecraft:furnace")
    w.store(Dimension.OVERWORLD).put_entity(BlockEntity("furnace", (cx + 3, gy, cz - 2), new_furnace_data()))
    _chest(w, Dimension.OVERWORLD, cx + 4, gy, cz - 2, [SimStack("minecraft:iron_ingot", 4), SimStack("minecraft:bread", 3)])
    w.day_time = 18000
    w.igt_offset_ticks = 18000
    yaw = 180.0
    _place(w, Dimension.OVERWORLD, cx + 0.5, float(gy), cz + 0.5, yaw, 10.0)
    _give(w, [("minecraft:stone_axe", 1), ("minecraft:cobblestone", 32), ("minecraft:cooked_beef", 8), ("minecraft:stone_pickaxe", 1)])
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    dist = float(params.get("distance", rng.uniform(8.0, 12.0)))
    ang = math.radians(rng.uniform(-60.0, 60.0))  # behind the player (+z is behind when facing north)
    ex, ez = cx + 0.5 + math.sin(ang) * dist, cz + 0.5 + math.cos(ang) * dist
    m = w.spawn_mob("creeper", Dimension.OVERWORLD, (ex, float(gy), ez), persistent=True)
    _meta(w, "creeper_at_base", base=(cx, gy, cz), chest=(cx + 4, gy, cz - 2), creeper_id=m.id, creeper_distance=round(dist, 2), start_tick=w.tick, survive_ticks=int(params.get("survive_ticks", 600)))
    return w


def _creeper_success(w: SimWorld) -> bool:
    """Resolved: alive, never died, no explosion hurt the player, and the creeper is dead or
    the survival window passed with it outside the fuse-cancel distance."""
    t = SimTruthView(w)
    meta = w.scenario_meta
    if not t.alive or t.deaths or any(d[1] == "explosion" for d in w.player.damage_log):
        return False
    cid = meta["creeper_id"]
    creeper = w.entities.get(cid)
    if creeper is None or creeper.removed:
        return any(e.data.get("id") == cid for e in w.events("mob_killed"))
    p = w.player
    far = creeper.dim is not p.dim or creeper.distance_to(p.x, p.y, p.z) >= w.rules.creeper_cancel_blocks
    return far and w.tick - meta["start_tick"] >= meta["survive_ticks"]


def _lava_pool_portal_site(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "lava_pool")
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    sx, _, sz = w.world_spawn
    cx, cz = int(math.floor(sx)), int(math.floor(sz))
    gy = _ground(w, cx, cz)
    _arena(w, Dimension.OVERWORLD, cx, cz, 12, gy, "minecraft:stone", clear=9, under="minecraft:stone")
    a, b = rng.choice([(4, 3), (4, 4), (5, 3), (3, 4)])
    px, pz = cx + 3, cz - 1
    pool = []
    for i in range(a):
        for j in range(b):
            _set(w, Dimension.OVERWORLD, px + i, gy - 1, pz + j, "minecraft:lava")
            pool.append((px + i, gy - 1, pz + j))
    wx, wz = cx - 6, cz + rng.randint(-2, 2)
    pond = []
    for i in range(2):
        for j in range(2):
            _set(w, Dimension.OVERWORLD, wx + i, gy - 1, wz + j, "minecraft:water")
            pond.append((wx + i, gy - 1, wz + j))
    w.day_time = 1000
    _place(w, Dimension.OVERWORLD, cx + 0.5, float(gy), cz + 0.5, -90.0, 20.0)
    _give(w, [("minecraft:water_bucket", 1), ("minecraft:flint_and_steel", 1), ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 64), ("minecraft:dirt", 32), ("minecraft:cooked_beef", 8)])
    if int(params.get("buckets", 1)) >= 2:
        _give(w, [("minecraft:bucket", int(params["buckets"]) - 1)])
    center = (px + a / 2.0, float(gy - 1), pz + b / 2.0)
    _meta(w, "lava_pool_portal_site", pool=pool, pond=pond, pool_center=center, sources=a * b)
    return w


def _portal_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    c = w.scenario_meta["pool_center"]
    return t.alive and t.portal_near(Dimension.OVERWORLD, c, 16.0) is not None


def _booth_barter_site(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "booth")
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    cx, cz = rng.randint(-200, 200), rng.randint(-200, 200)
    fy = _nether_site(w, cx, cz)
    _arena(w, Dimension.NETHER, cx, cz, 16, fy, "minecraft:blackstone", clear=10, under="minecraft:netherrack")
    _place(w, Dimension.NETHER, cx + 0.5, float(fy), cz + 0.5, 0.0, 10.0)
    ingots = int(params.get("ingots", 100))
    _give(w, [("minecraft:gold_ingot", ingots), ("minecraft:cobblestone", 64), ("minecraft:stone_pickaxe", 1), ("minecraft:cooked_beef", 10)])
    _wear(w, "minecraft:golden_boots")
    n = int(params.get("piglins", rng.randint(3, 5)))
    gx, gz = cx + rng.choice([-1, 1]) * rng.randint(5, 7), cz + rng.choice([-1, 1]) * rng.randint(5, 7)
    ids = []
    for i in range(n):
        m = w.spawn_mob("piglin", Dimension.NETHER, (gx + 0.5 + (i % 3) - 1, float(fy), gz + 0.5 + (i // 3) - 1), persistent=True, home=(gx, gz))
        ids.append(m.id)
    if params.get("baby", rng.random() < 0.3):
        m = w.spawn_mob("piglin", Dimension.NETHER, (gx + 0.5, float(fy), gz + 2.5), persistent=True, baby=True, home=(gx, gz))
        ids.append(m.id)
    _meta(w, "booth_barter_site", center=(cx, fy, cz), piglin_group=(gx, fy, gz), piglins=ids, ingots=ingots, target_pearls=int(params.get("target", 12)))
    return w


def _booth_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and t.piglins_angered() == 0 and t.count("minecraft:ender_pearl") >= int(w.scenario_meta["target_pearls"])


def _booth_metrics(w: SimWorld) -> dict[str, Any]:
    t = SimTruthView(w)
    return {
        "pearls": t.count("minecraft:ender_pearl"),
        "ingots_left": t.count("minecraft:gold_ingot"),
        "barters": len(t.barters()),
        "piglins_angered": t.piglins_angered(),
        "items_destroyed": len(w.events("item_destroyed")),
        "ticks": w.tick,
    }


def _spawner_bunker_site(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "bunker")
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    cx, cz = rng.randint(-300, 300), rng.randint(-300, 300)
    fy = _nether_site(w, cx, cz) + 6
    _arena(w, Dimension.NETHER, cx, cz, 7, fy, "minecraft:nether_bricks", clear=8, under="minecraft:nether_bricks")
    st = w.store(Dimension.NETHER)
    _set(w, Dimension.NETHER, cx, fy, cz, "minecraft:spawner")
    st.put_entity(BlockEntity("spawner", (cx, fy, cz), {"mob": "blaze", "delay": 40}))
    L = 14
    for k in range(8, 8 + L):
        x = cx - k
        for zz in range(cz - 2, cz + 3):
            _set(w, Dimension.NETHER, x, fy - 1, zz, "minecraft:nether_bricks")
            for y in range(fy, fy + 4):
                edge = abs(zz - cz) == 2 or y == fy + 3
                _set(w, Dimension.NETHER, x, y, zz, "minecraft:nether_bricks" if edge else "minecraft:air")
    start = int(params.get("start_distance", rng.randint(12, 15)))
    _place(w, Dimension.NETHER, cx - start + 0.5, float(fy), cz + 0.5, -90.0, 0.0)
    potion = params.get("fire_resistance", rng.random() < 0.6)
    items: list[Any] = [("minecraft:stone_axe", 1), ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 16), ("minecraft:stone_pickaxe", 1)]
    if potion:
        items.append(("minecraft:potion", 1, "fire_resistance"))
    _give(w, items)
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    _wear(w, "minecraft:golden_boots")
    _meta(w, "spawner_bunker_site", spawner=(cx, fy, cz), corridor_start=(cx - 8, fy, cz), fire_resistance=bool(potion), target_rods=int(params.get("target", 7)))
    return w


def _bunker_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and not t.deaths and t.count("minecraft:blaze_rod") >= int(w.scenario_meta["target_rods"])


def _stronghold_dig_site(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "dig")
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    sh = w.profile.strongholds[0]
    tx, tz = sh.eye_target
    dist = float(params.get("distance", rng.uniform(600.0, 900.0)))
    ang = rng.random() * 2 * math.pi
    x, z = tx + math.cos(ang) * dist, tz + math.sin(ang) * dist
    sx, sy, sz = w._safe_surface(Dimension.OVERWORLD, x, z)
    yaw = math.degrees(math.atan2(-(tx - sx), tz - sz))
    w.day_time = 2000
    _place(w, Dimension.OVERWORLD, sx, sy, sz, yaw + rng.uniform(-40, 40), 0.0)
    _give(w, [("minecraft:ender_eye", int(params.get("eyes", 14))), ("minecraft:iron_pickaxe", 1), ("minecraft:water_bucket", 1), ("minecraft:cobblestone", 64), ("minecraft:dirt", 32), ("minecraft:cooked_beef", 16), ("minecraft:stone_axe", 1), ("minecraft:white_bed", 1)])
    layout = w.structures.stronghold_layouts[0]
    _meta(w, "stronghold_dig_site", target=(tx, tz), start_distance=round(dist, 1), stronghold_chunk=sh.chunk, root_room=layout.room_center(layout.rooms[0]), floor_y=sh.floor_y)
    return w


def _dig_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and t.stronghold_room(0) is not None


def _stronghold_portal_room(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    sh = w.profile.strongholds[0]
    layout = w.structures.stronghold_layouts[0]
    pr = layout.rooms[layout.portal_room]
    parent = layout.rooms[pr.parent] if pr.parent is not None else pr
    x0, y0, z0, x1, y1, z1 = layout.room_box(pr)
    cx, cz = (x0 + x1) // 2, (z0 + z1) // 2
    pcx, pcy, pcz = layout.room_center(parent)
    dx, dz = pr.cell[0] - parent.cell[0], pr.cell[1] - parent.cell[1]
    yaw = math.degrees(math.atan2(-dx, dz))
    w.day_time = 6000
    _place(w, Dimension.OVERWORLD, pcx, float(y0 + 1), pcz, yaw, 0.0)
    w.store(Dimension.OVERWORLD).get(cx, y0 + 2, cz)  # generate the portal room now
    need = 12 - sum(sh.prefilled)
    _give(w, [("minecraft:ender_eye", need + int(params.get("spare_eyes", 2))), ("minecraft:stone_axe", 1), ("minecraft:white_bed", 1), ("minecraft:chest", 1), ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 8), ("minecraft:iron_pickaxe", 1), ("minecraft:bread", 4)])
    _meta(w, "stronghold_portal_room", portal_center=(cx, y0 + 2, cz), portal_room_box=(x0, y0, z0, x1, y1, z1), prefilled=sum(sh.prefilled), eyes_needed=need, spawner=(cx, y0 + 2, z1 - 1))
    return w


def _portal_room_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    c = w.scenario_meta["portal_center"]
    cpos = (c[0] + 0.5, float(c[1]), c[2] + 0.5)
    active = t.end_portal_active(tuple(c)) or t.dim is Dimension.END
    return t.alive and active and t.respawn_near(cpos, 16.0) and bool(t.chests_near(Dimension.OVERWORLD, cpos, 16.0))


def _end_world(seed: int, config: SimConfig | None, facts: FactBase | None, arrival: EndArrival | None, **cfg_kw: Any) -> SimWorld:
    cfg = _cfg(config, seed, **cfg_kw)
    from .rules import SimRules, load_sim_facts

    rules = SimRules(facts or load_sim_facts(), overrides=cfg.fact_overrides)
    prof = SeedProfile.from_seed(seed, rules)
    if arrival is not None:
        prof = prof.model_copy(update={"end_arrival": arrival})
    w = SimWorld(cfg, rules=rules, profile=prof)
    w.enter_end()
    return w


def _end_arrival(kind: str) -> Builder:
    def build(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
        rng = _scenario_rng(seed, f"end_{kind}")
        if kind == "gap":
            arr = EndArrival(kind="gap", gap=int(params.get("gap", rng.randint(20, 30))))
        else:
            deep = params.get("deep", rng.random() < 0.5)
            arr = EndArrival(kind="buried_deep" if deep else "buried_shallow", depth=int(params.get("depth", rng.randint(5, 8) if deep else rng.randint(2, 4))))
        w = _end_world(seed, config, facts, arr, natural_spawning=False)
        _give(w, [("minecraft:cobblestone", 128), ("minecraft:iron_pickaxe", 1), ("minecraft:cooked_beef", 8), ("minecraft:bow", 1), ("minecraft:arrow", 32), ("minecraft:stone_axe", 1)])
        _meta(w, f"end_arrival_{kind}", arrival=arr.model_dump(), platform=w.rules.end_platform[0])
        return w

    return build


def _end_arrival_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and not t.deaths and t.inside_pillar_ring()


def _perched_dragon(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "perched")
    w = _end_world(seed, config, facts, EndArrival(kind="open"), natural_spawning=False)
    for e in list(w.entities.values()):
        if isinstance(e, EndCrystal):
            e.removed = True
        elif getattr(e, "kind", "") == "enderman":
            e.removed = True
    fx, fy, fz = w.end_gen.fountain
    ang = rng.random() * 2 * math.pi
    r = float(params.get("distance", rng.uniform(7.0, 10.0)))
    px, pz = fx + 0.5 + math.cos(ang) * r, fz + 0.5 + math.sin(ang) * r
    py = float(w.store(Dimension.END).surface_y(math.floor(px), math.floor(pz)))
    yaw = math.degrees(math.atan2(-(fx + 0.5 - px), fz + 0.5 - pz))
    _place(w, Dimension.END, px, py, pz, yaw, 15.0)
    _give(w, [("minecraft:stone_axe", 1), ("minecraft:cooked_beef", 16), ("minecraft:cobblestone", 64), ("minecraft:stone_pickaxe", 1)])
    d = w.dragon
    assert d is not None
    d.health = float(params.get("dragon_health", d.max_health))
    d.phase = "landing"
    d.phase_ticks = 0
    d.land_from = (fx + 30.0, fy + 20.0, fz + 0.5)
    _meta(w, "perched_dragon", fountain=(fx, fy, fz), start_distance=round(r, 2))
    return w


def _perched_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.dragon_dead and t.alive and not t.deaths


def _death_base(seed: int, config: SimConfig | None, facts: FactBase | None, name: str) -> tuple[SimWorld, random.Random, dict[str, Any]]:
    rng = _scenario_rng(seed, name)
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    base = _ow_base(w, rng)
    ax, ay, az = base["ow_portal"]
    _place(w, Dimension.OVERWORLD, ax + 0.5, float(ay), az + 0.5)
    w.travel_nether_portal()
    p = w.player
    base["nether_portal"] = (math.floor(p.x), math.floor(p.y), math.floor(p.z))
    return w, rng, base


def _death_in_nether_items(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    w, rng, base = _death_base(seed, config, facts, "death_items")
    nx, ny, nz = base["nether_portal"]
    length = int(params.get("distance", rng.randint(40, 80)))
    end = _nether_corridor(w, (nx + 2, ny, nz), length)
    _place(w, Dimension.NETHER, end[0] + 0.5, float(end[1]), end[2] + 0.5)
    carried = [("minecraft:ender_pearl", int(params.get("pearls", 10))), ("minecraft:blaze_rod", int(params.get("rods", 3))), ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 40), ("minecraft:cooked_beef", 4)]
    _give(w, carried)
    _wear(w, "minecraft:golden_boots")
    w.kill_player(DamageKind.MELEE, source="zombified_piglin")
    pre = int(params.get("loaded_ticks_elapsed", rng.randint(200, 1200)))
    for e in w.entities.values():
        if getattr(e, "kind", "") == "item":
            e.loaded_age = pre
    _meta(w, "death_in_nether_items", **base, death_point=end, expected={k: n for k, n in carried[:2]}, loaded_ticks_elapsed=pre)
    return w


def _items_recovered(w: SimWorld) -> bool:
    t = SimTruthView(w)
    exp = w.scenario_meta["expected"]
    return t.alive and all(t.count(k) >= n for k, n in exp.items())


def _death_in_lava(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    w, rng, base = _death_base(seed, config, facts, "death_lava")
    nx, ny, nz = base["nether_portal"]
    length = rng.randint(20, 40)
    end = _nether_corridor(w, (nx + 2, ny, nz), length)
    ex, ey, ez = end
    _fill(w, Dimension.NETHER, ex - 1, ey - 1, ez - 1, ex + 1, ey - 1, ez + 1, "minecraft:lava")
    _place(w, Dimension.NETHER, ex + 0.5, float(ey - 1) + 0.2, ez + 0.5)
    _give(w, [("minecraft:ender_pearl", 8), ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 40), ("minecraft:cooked_beef", 4)])
    _wear(w, "minecraft:golden_boots")
    w.kill_player(DamageKind.LAVA, source="lava")
    _meta(w, "death_in_lava", **base, death_point=end)
    return w


def _lava_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and t.dim is Dimension.OVERWORLD and t.count("minecraft:stone_pickaxe") >= 1


def _destroyed_chest(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "destroyed_chest")
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    base = _ow_base(w, rng, spare_kit=False)
    bx, by, bz = base["bed"]
    chest = (bx + 4, by, bz)  # far enough that a feet-level creeper blast spares the bed
    bank = [SimStack("minecraft:ender_pearl", 12), SimStack("minecraft:blaze_rod", 7), SimStack("minecraft:potion", 1, "fire_resistance")]
    _chest(w, Dimension.OVERWORLD, *chest, [s.copy() for s in bank])
    blast = (chest[0] + 1.5, float(chest[1]), chest[2] + 0.5)  # a creeper's feet beside the chest (explosions centre on the feet)
    w.explode(Dimension.OVERWORLD, blast, w.rules.explosion_powers["creeper"], source="creeper")
    w.run(30)
    _place(w, Dimension.OVERWORLD, bx + 0.5, float(by) + 0.6, bz - 1.5)
    w.player.y = float(w.store(Dimension.OVERWORLD).surface_y(bx, bz - 2))
    _give(w, [("minecraft:chest", 1), ("minecraft:cobblestone", 32), ("minecraft:stone_pickaxe", 1), ("minecraft:cooked_beef", 6)])
    _meta(w, "destroyed_chest", **base, chest=chest, expected={"minecraft:ender_pearl": 12, "minecraft:blaze_rod": 7}, blast=blast)
    return w


def _rebanked(w: SimWorld) -> bool:
    t = SimTruthView(w)
    if not t.alive:
        return False
    bed = w.scenario_meta["bed"]
    pos = (bed[0] + 0.5, float(bed[1]), bed[2] + 0.5)
    chests = t.chests_near(Dimension.OVERWORLD, pos, 8.0)
    for item, n in w.scenario_meta["expected"].items():
        held = t.count(item)
        banked = sum(c.get(item, 0) for _, c in chests)
        if held + banked < n:
            return False
        if banked and not t.sealed_chest_near(Dimension.OVERWORLD, pos, 8.0):
            return False
    return True


def _nether_arrival(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "nether_arrival")
    w = SimWorld(_cfg(config, seed), facts=facts)
    base = _ow_base(w, rng)
    ax, ay, az = base["ow_portal"]
    _place(w, Dimension.OVERWORLD, ax + 0.5, float(ay), az + 0.5)
    w.travel_nether_portal()
    w.igt_offset_ticks = 12 * 1200
    _give(w, [("minecraft:iron_pickaxe", 1), ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 64), ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 12), ("minecraft:white_bed", 1), ("minecraft:flint_and_steel", 1), ("minecraft:bucket", 1), ("minecraft:oak_boat", 1)])
    w.player.inventory.offhand = SimStack("minecraft:shield", 1)
    p = w.player
    _meta(w, "nether_arrival", **base, arrival=(p.x, p.y, p.z), regions=[r.model_dump() for r in w.nether_planner.around(p.x, p.z, 1)])
    return w


def _bridge_bastion(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "bridge_bastion")
    w = SimWorld(_cfg(config, seed, natural_spawning=False), facts=facts)
    cx, cz = 2000 + rng.randint(0, 400), 2000 + rng.randint(0, 400)
    dist = rng.uniform(50, 80)
    ang = rng.random() * 2 * math.pi
    bx, bz = int(cx + math.cos(ang) * dist), int(cz + math.sin(ang) * dist)
    reg = NetherRegion(rx=999, rz=999, kind="bastion", x=bx, z=bz, bastion_type=params.get("bastion_type", "bridge"))
    rec, build = _bastion_plan(w, reg)
    w.structures.add(rec, build)
    fy = _nether_site(w, cx, cz)
    _arena(w, Dimension.NETHER, cx, cz, 4, fy, "minecraft:netherrack", clear=5)
    _place(w, Dimension.NETHER, cx + 0.5, float(fy), cz + 0.5, math.degrees(math.atan2(-(bx - cx), bz - cz)), 0.0)
    _give(w, [("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 10), ("minecraft:stone_axe", 1)])
    _wear(w, "minecraft:golden_boots")
    w.store(Dimension.NETHER).get(bx, int(rec.center[1]), bz)  # build the bastion now
    _meta(w, "bridge_bastion", bastion=rec.center, bastion_type=reg.bastion_type, gold_blocks=rec.attrs.get("gold_blocks"))
    return w


def _bridge_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    gold = t.count("minecraft:gold_block") * 9 + t.count("minecraft:gold_ingot")
    return t.alive and t.piglins_angered() == 0 and gold >= 16 * 9 * 0.99


def _warped_forest_hunt(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "warped")
    w = SimWorld(_cfg(config, seed), facts=facts)
    ng = w.nether_gen
    spot = None
    for r in range(0, 3000, 48):
        for k in range(16):
            a = 2 * math.pi * k / 16 + rng.random() * 0.2
            x, z = int(math.cos(a) * r), int(math.sin(a) * r)
            if ng.biome_at(x, z) == "warped_forest" and ng.floor_at(x, z) - 1 >= ng.lava_sea:
                spot = (x, z)
                break
        if spot:
            break
    assert spot is not None, "no warped forest found"
    x, z = spot
    fy = _nether_site(w, x, z)
    _arena(w, Dimension.NETHER, x, z, 3, fy, "minecraft:warped_nylium", clear=4)
    _place(w, Dimension.NETHER, x + 0.5, float(fy), z + 0.5, rng.uniform(-180, 180), 30.0)
    _give(w, [("minecraft:stone_axe", 1), ("minecraft:netherrack", 64), ("minecraft:cobblestone", 64), ("minecraft:cooked_beef", 16), ("minecraft:stone_pickaxe", 1)])
    _wear(w, "minecraft:golden_boots")
    _meta(w, "warped_forest_hunt", forest=(x, fy, z), target_pearls=int(params.get("target", 12)))
    return w


def _warped_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and t.count("minecraft:ender_pearl") >= int(w.scenario_meta["target_pearls"])


def _end_crystals(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "crystals")
    w = _end_world(seed, config, facts, EndArrival(kind="open"), natural_spawning=False)
    ang = rng.random() * 2 * math.pi
    r = float(params.get("distance", rng.uniform(22.0, 30.0)))
    px, pz = math.cos(ang) * r, math.sin(ang) * r
    py = float(w.store(Dimension.END).surface_y(math.floor(px), math.floor(pz)))
    _place(w, Dimension.END, math.floor(px) + 0.5, py, math.floor(pz) + 0.5, 0.0, 0.0)
    _give(w, [("minecraft:bow", 1), ("minecraft:arrow", 64), ("minecraft:cobblestone", 128), ("minecraft:water_bucket", 1), ("minecraft:cooked_beef", 16), ("minecraft:stone_axe", 1), ("minecraft:iron_pickaxe", 1)])
    _meta(w, "end_crystals", start=(px, py, pz), crystals=10)
    return w


def _crystals_success(w: SimWorld) -> bool:
    t = SimTruthView(w)
    return t.alive and not any(isinstance(e, EndCrystal) and not e.removed for e in w.entities.values())


def _credits(w: SimWorld) -> bool:
    return SimTruthView(w).credits_seen


def _alive(w: SimWorld) -> bool:
    return SimTruthView(w).alive


def _basic_metrics(w: SimWorld) -> dict[str, Any]:
    t = SimTruthView(w)
    return {"ticks": w.tick, "alive": t.alive, "deaths": len(t.deaths), "dimension": t.dim.value, "health": round(t.health, 2)}


SCENARIOS: dict[str, Scenario] = {
    s.name: s
    for s in (
        Scenario("fresh_spawn", "A whole fresh world from spawn; success is the credits.", "overworld_kit", _fresh_spawn, _credits, _basic_metrics, ("full_run",)),
        Scenario("dusk_on_surface", "Day time near 12,000 on the surface with a bed; sleep or seal in before monsters spawn.", "overworld_kit", _dusk_on_surface, _dusk_success, _basic_metrics, ("deadline", "survival")),
        Scenario("creeper_at_base", "Night at a small base, a creeper approaching from behind; shield in the offhand.", "overworld_kit", _creeper_at_base, _creeper_success, _basic_metrics, ("survival", "reflex")),
        Scenario("lava_pool_portal_site", "Surface lava pool with 12-20 sources and a water pond; cast and light a portal.", "portal", _lava_pool_portal_site, _portal_success, _basic_metrics, ("set_piece",)),
        Scenario("booth_barter_site", "Nether flat with 3-5 adult piglins; gold boots and about 100 ingots; booth barter.", "pearls", _booth_barter_site, _booth_success, _booth_metrics, ("set_piece",)),
        Scenario("spawner_bunker_site", "Fortress platform with a blaze spawner and a roofed approach; 7 rods.", "fortress", _spawner_bunker_site, _bunker_success, _basic_metrics, ("set_piece",)),
        Scenario("stronghold_dig_site", "600-900 blocks from a stronghold with 14 eyes; triangulate, confirm a sinking eye, dig in.", "exit_locate", _stronghold_dig_site, _dig_success, _basic_metrics, ("set_piece",)),
        Scenario("stronghold_portal_room", "Next to the portal room: spawner, frames (prefilled per seed), bed, chest, last eye.", "stronghold", _stronghold_portal_room, _portal_room_success, _basic_metrics, ("set_piece",)),
        Scenario("end_arrival_gap", "End platform with a 20-30 block void gap to the island; sneak-bridge west.", "end_arrival", _end_arrival("gap"), _end_arrival_success, _basic_metrics, ("fallback",)),
        Scenario("end_arrival_buried", "End platform buried in end stone (shallow or deep); staircase up the west side.", "end_arrival", _end_arrival("buried"), _end_arrival_success, _basic_metrics, ("fallback",)),
        Scenario("perched_dragon", "Crystals gone, dragon landing on the fountain, player 7-10 blocks away with an axe.", "dragon", _perched_dragon, _perched_success, _basic_metrics, ("set_piece",)),
        Scenario("death_in_nether_items", "Died to a mob in the Nether 40-80 blocks from the portal; bed and spare kit at the Overworld portal.", "fortress", _death_in_nether_items, _items_recovered, _basic_metrics, ("recovery",)),
        Scenario("death_in_lava", "Died in Nether lava (items destroyed); bed and spare-kit chest at the Overworld portal.", "fortress", _death_in_lava, _lava_success, _basic_metrics, ("recovery",)),
        Scenario("destroyed_chest", "The bank chest beside the bed was blown up; pearls, rods and a potion lie around the crater.", "fortress", _destroyed_chest, _rebanked, _basic_metrics, ("recovery", "invariant")),
        Scenario("nether_arrival", "Just through the home portal into the Nether with the full kit.", "nether_search", _nether_arrival, _alive, _basic_metrics, ("phase",)),
        Scenario("bridge_bastion", "A Bridge bastion 50-80 blocks away; mine the 16-block chalice from outside.", "pearls", _bridge_bastion, _bridge_success, _basic_metrics, ("set_piece",)),
        Scenario("warped_forest_hunt", "Standing in a warped forest with blocks and an axe; enderman cell hunt.", "pearls", _warped_forest_hunt, _warped_success, _basic_metrics, ("fallback",)),
        Scenario("end_crystals", "On the island 22-30 blocks from the fountain with a bow and 64 arrows; ten crystals up.", "dragon", _end_crystals, _crystals_success, _basic_metrics, ("set_piece",)),
    )
}
SCENARIOS["full_run"] = SCENARIOS["fresh_spawn"]


def list_scenarios() -> list[str]:
    return sorted(SCENARIOS)


def parse_scenario_ref(ref: str) -> tuple[str, int, dict[str, Any]]:
    """``"name"`` | ``"name:seed"`` | ``"name:seed?key=value&..."`` -> (name, seed, params)."""
    params: dict[str, Any] = {}
    if "?" in ref:
        ref, q = ref.split("?", 1)
        for part in q.split("&"):
            if not part:
                continue
            k, _, v = part.partition("=")
            params[k] = _coerce(v)
    name, _, seed = ref.partition(":")
    return name, int(seed) if seed else 0, params


def _coerce(v: str) -> Any:
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        return v


def build_scenario(name: str, seed: int = 0, *, config: SimConfig | None = None, facts: FactBase | None = None, **params: Any) -> SimWorld:
    """Build a scenario world by name (see :data:`SCENARIOS`)."""
    sc = SCENARIOS.get(name)
    if sc is None:
        raise KeyError(f"unknown sim scenario {name!r}; known: {', '.join(list_scenarios())}")
    w = sc.builder(int(seed), config, facts, {**sc.defaults, **params})
    w.scenario_name = sc.name
    if not hasattr(w, "scenario_meta"):
        w.scenario_meta = {}
    return w
