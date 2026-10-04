"""Structure stubs and the lazy structure index.

Every structure is a :class:`Blueprint` (cells, block entities, entity spawns) produced
by a builder from its plan the first time a chunk inside its bounding box is generated,
then stamped into each chunk as that chunk generates. Builders read terrain only through
the generators' pure column functions, so stamping is order-independent.

Stubs (positions and contents are what the route needs, not vanilla layouts):

* village: huts with beds, hay bales, a blacksmith chest (``sim.loot.village_blacksmith``)
  and an iron golem;
* shipwreck: a hull in a pond with supply, treasure and map chests (the map points at the
  buried treasure); buried treasure: a chest at the fact chunk offset under the surface;
* ruined portal: a partial obsidian frame and a chest whose lighter and gold-armour odds
  are read from ``loot.ruined_portal``;
* lava pool: a basin of lava sources on the surface;
* bastion (four types, gold from ``bastion.gold_blocks``): blackstone ramparts; Bridge has
  the 16-block chalice reachable from outside at ``chalice_height``; Housing and Treasure
  place gold in rampart walls; Treasure has a treasure room (lava, magma, gold, spawner);
  Stables has hoglins and little gold; persistent piglins (``piglin.baby_fraction`` babies);
* fortress: a nether-brick bridge (open and roofed sections) with blaze spawners on open
  platforms and wither skeletons in the corridors;
* stronghold: the room lattice from :mod:`.stronghold` with libraries, prisons, chests and
  the portal room (12 frames, prefilled per plan, lava under the frame, silverfish spawner).
"""

import math
import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from rsg.core.units import Dimension

from .chunks import META_EYE, META_HEAD, BlockEntity, Chunk, DimStore
from .inventory import SimStack, new_furnace_data
from .rng import hash_ints
from .seedprofile import NetherRegion, OverworldStructure, StrongholdPlan
from .stronghold import StrongholdLayout, generate_layout

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["Blueprint", "StructureIndex", "StructureRecord", "chest_slots", "roll_loot", "ruined_portal_loot"]


@dataclass
class StructureRecord:
    kind: str
    dim: Dimension
    center: tuple[float, float, float]
    bbox: tuple[int, int, int, int]  # x0, z0, x1, z1
    attrs: dict[str, Any] = field(default_factory=dict)
    built: bool = False
    mob_ids: list[int] = field(default_factory=list)


class Blueprint:
    def __init__(self, world: "SimWorld") -> None:
        self.world = world
        self.reg = world.blocks
        self.cells: dict[tuple[int, int, int], tuple[int, int]] = {}
        self.block_entities: list[BlockEntity] = []
        self.entities: list[tuple[str, tuple[float, float, float], dict[str, Any]]] = []

    def put(self, x: int, y: int, z: int, name: str, meta: int = 0) -> None:
        self.cells[(x, y, z)] = (self.reg.id(name), meta)

    def fill(self, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, name: str, meta: int = 0) -> None:
        bid = self.reg.id(name)
        for x in range(min(x0, x1), max(x0, x1) + 1):
            for y in range(min(y0, y1), max(y0, y1) + 1):
                for z in range(min(z0, z1), max(z0, z1) + 1):
                    self.cells[(x, y, z)] = (bid, meta)

    def shell(self, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, wall: str, inside: str = "minecraft:air") -> None:
        self.fill(x0, y0, z0, x1, y1, z1, wall)
        if x1 - x0 >= 2 and y1 - y0 >= 2 and z1 - z0 >= 2:
            self.fill(x0 + 1, y0 + 1, z0 + 1, x1 - 1, y1 - 1, z1 - 1, inside)

    def chest(self, x: int, y: int, z: int, stacks: list[SimStack], rng: random.Random) -> None:
        self.put(x, y, z, "minecraft:chest")
        self.block_entities.append(BlockEntity("chest", (x, y, z), {"slots": chest_slots(rng, stacks)}))

    def spawner(self, x: int, y: int, z: int, mob: str) -> None:
        self.put(x, y, z, "minecraft:spawner")
        self.block_entities.append(BlockEntity("spawner", (x, y, z), {"mob": mob, "delay": 20}))

    def bed(self, x: int, y: int, z: int, facing: int) -> None:
        """Bed with its foot at (x, y, z); facing 0 south, 1 west, 2 north, 3 east."""
        dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[facing]
        self.put(x, y, z, "minecraft:white_bed", facing)
        self.put(x + dx, y, z + dz, "minecraft:white_bed", facing | META_HEAD)
        self.block_entities.append(BlockEntity("bed", (x, y, z), {"color": "white", "head": (x + dx, y, z + dz)}))

    def entity(self, kind: str, pos: tuple[float, float, float], **kw: Any) -> None:
        self.entities.append((kind, pos, kw))

    def bbox(self) -> tuple[int, int, int, int]:
        xs = [p[0] for p in self.cells] or [0]
        zs = [p[2] for p in self.cells] or [0]
        return (min(xs), min(zs), max(xs), max(zs))

    def by_chunk(self) -> dict[tuple[int, int], list[tuple[int, int, int, int, int]]]:
        out: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = {}
        for (x, y, z), (b, m) in self.cells.items():
            out.setdefault((x >> 4, z >> 4), []).append((x, y, z, b, m))
        return out


def roll_loot(rng: random.Random, table: dict[str, Any]) -> list[SimStack]:
    out: list[SimStack] = []
    pmf = table.get("iron_pmf")
    if pmf:
        u = rng.random() * sum(float(v) for v in pmf.values())
        acc = 0.0
        for k, v in pmf.items():
            acc += float(v)
            if u < acc:
                n = int(k)
                if n > 0:
                    out.append(SimStack("minecraft:iron_ingot", n))
                break
    for item, p, lo, hi in table.get("extra", []):
        if rng.random() < float(p):
            out.append(SimStack(str(item), rng.randint(int(lo), int(hi))))
    return out


def ruined_portal_loot(rng: random.Random, rules: Any) -> list[SimStack]:
    """Ruined-portal chest: lighter and gold-armour odds from the core fact ``loot.ruined_portal``."""
    lr = rules.value("loot.ruined_portal")
    stacks: list[SimStack] = []
    if rng.random() < float(lr["flint_and_steel_or_fire_charge"]):
        stacks.append(SimStack("minecraft:flint_and_steel", 1) if rng.random() < 0.5 else SimStack("minecraft:fire_charge", 1))
    if rng.random() < float(lr["gold_armour_piece"]):
        stacks.append(SimStack(rng.choice(["minecraft:golden_boots", "minecraft:golden_helmet", "minecraft:golden_chestplate", "minecraft:golden_leggings"]), 1))
    stacks += roll_loot(rng, rules.table("loot")["ruined_portal"])
    return stacks


def chest_slots(rng: random.Random, stacks: list[SimStack]) -> list[SimStack | None]:
    slots: list[SimStack | None] = [None] * 27
    free = list(range(27))
    rng.shuffle(free)
    for st in stacks:
        if not free:
            break
        slots[free.pop()] = st
    return slots


@dataclass
class _Plan:
    record: StructureRecord
    build: Callable[[], Blueprint]
    blueprint: Blueprint | None = None
    chunks: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] | None = None


class StructureIndex:
    """Lazily built structures per dimension, stamped into chunks at generation time."""

    def __init__(self, world: "SimWorld") -> None:
        self.world = world
        self.plans: dict[Dimension, list[_Plan]] = {d: [] for d in Dimension}
        self.records: list[StructureRecord] = []
        self.stronghold_layouts: dict[int, StrongholdLayout] = {}
        self._nether_done: set[tuple[int, int]] = set()

    # -- registration --------------------------------------------------------------------------------------------
    def add(self, record: StructureRecord, build: Callable[[], Blueprint]) -> StructureRecord:
        plan = _Plan(record, build)
        self.plans[record.dim].append(plan)
        self.records.append(record)
        store = self.world.stores.get(record.dim)
        if store is not None:
            x0, z0, x1, z1 = record.bbox
            for cx in range(x0 >> 4, (x1 >> 4) + 1):
                for cz in range(z0 >> 4, (z1 >> 4) + 1):
                    if store.has_chunk(cx, cz):
                        self._apply_to_existing(plan, store, cx, cz)
        return record

    def of_kind(self, kind: str, dim: Dimension | None = None) -> list[StructureRecord]:
        return [r for r in self.records if r.kind == kind and (dim is None or r.dim is dim)]

    def nearest(self, kind: str, dim: Dimension, x: float, z: float) -> StructureRecord | None:
        rs = self.of_kind(kind, dim)
        return min(rs, key=lambda r: math.hypot(r.center[0] - x, r.center[2] - z)) if rs else None

    # -- stamping -------------------------------------------------------------------------------------------------
    def _ensure(self, plan: _Plan) -> None:
        if plan.blueprint is None:
            bp = plan.build()
            plan.blueprint = bp
            plan.chunks = bp.by_chunk()
            plan.record.built = True
            for be in bp.block_entities:
                self.world.store(plan.record.dim).put_entity(be)
            for kind, pos, kw in bp.entities:
                e = self.world.spawn_structure_entity(plan.record, kind, pos, kw)
                if e is not None:
                    plan.record.mob_ids.append(e.id)

    def _apply_to_existing(self, plan: _Plan, store: DimStore, cx: int, cz: int) -> None:
        self._ensure(plan)
        assert plan.chunks is not None
        for (x, y, z, b, m) in plan.chunks.get((cx, cz), ()):
            store.set(x, y, z, b, m)

    def on_chunk(self, store: DimStore, chunk: Chunk) -> None:
        dim = store.dim
        if dim is Dimension.NETHER:
            self._plan_nether_near(chunk.cx * 16 + 8, chunk.cz * 16 + 8)
        cx, cz = chunk.cx, chunk.cz
        x0w, z0w = cx * 16, cz * 16
        for plan in self.plans[dim]:
            bx0, bz0, bx1, bz1 = plan.record.bbox
            if bx1 < x0w or bx0 > x0w + 15 or bz1 < z0w or bz0 > z0w + 15:
                continue
            self._ensure(plan)
            assert plan.chunks is not None
            entries = plan.chunks.get((cx, cz))
            if not entries:
                continue
            h = chunk.height
            for (x, y, z, b, m) in entries:
                if 0 <= y < h:
                    i = (y * 16 + (z & 15)) * 16 + (x & 15)
                    chunk.blocks[i] = b
                    chunk.meta[i] = m

    # -- Nether -------------------------------------------------------------------------------------------------
    def _plan_nether_near(self, x: float, z: float) -> None:
        planner = self.world.nether_planner
        margin = 160
        rx0, rz0 = planner.region_of(x - margin, z - margin)
        rx1, rz1 = planner.region_of(x + margin, z + margin)
        for rx in range(rx0, rx1 + 1):
            for rz in range(rz0, rz1 + 1):
                if (rx, rz) in self._nether_done:
                    continue
                self._nether_done.add((rx, rz))
                reg = planner.region(rx, rz)
                if reg.kind == "bastion":
                    self.add(*_bastion_plan(self.world, reg))
                elif reg.kind == "fortress":
                    self.add(*_fortress_plan(self.world, reg))
                else:
                    self.records.append(StructureRecord("none", Dimension.NETHER, (reg.x, 0.0, reg.z), (reg.x, reg.z, reg.x, reg.z), {"failed_reason": reg.failed_reason, "bastion_type": reg.bastion_type, "region": (rx, rz)}))

    # -- registration helpers ------------------------------------------------------------------------------------
    def register_overworld(self, s: OverworldStructure) -> StructureRecord:
        fn = {
            "village": _village_plan,
            "shipwreck": _shipwreck_plan,
            "buried_treasure": _buried_plan,
            "ruined_portal": _ruined_portal_plan,
            "lava_pool": _lava_pool_plan,
        }[s.kind]
        return self.add(*fn(self.world, s))

    def register_stronghold(self, plan: StrongholdPlan) -> StructureRecord:
        rng = random.Random(hash_ints(self.world.seed, "stronghold.layout", plan.index))
        layout = generate_layout(rng, plan.chunk, plan.floor_y, plan.portal_depth, self.world.rules.table("stronghold"))
        self.stronghold_layouts[plan.index] = layout
        xs = [layout.room_box(r)[0] for r in layout.rooms] + [layout.room_box(r)[3] for r in layout.rooms]
        zs = [layout.room_box(r)[2] for r in layout.rooms] + [layout.room_box(r)[5] for r in layout.rooms]
        pr = layout.rooms[layout.portal_room]
        rec = StructureRecord(
            "stronghold",
            Dimension.OVERWORLD,
            layout.room_center(layout.rooms[0]),
            (min(xs), min(zs), max(xs), max(zs)),
            {"index": plan.index, "chunk": plan.chunk, "portal_depth": plan.portal_depth, "rooms": len(layout.rooms), "portal_room_center": layout.room_center(pr), "eye_target": plan.eye_target},
        )
        return self.add(rec, lambda: _build_stronghold(self.world, plan, layout))


# --- Overworld builders --------------------------------------------------------------------------------------------


def _ground(world: "SimWorld", x: int, z: int) -> int:
    return world.ow_gen.height_at(x, z)


def _village_plan(world: "SimWorld", s: OverworldStructure) -> tuple[StructureRecord, Callable[[], Blueprint]]:
    cfg = world.rules.table("village")
    r = int(cfg["radius"])
    gy = _ground(world, s.x, s.z)
    rec = StructureRecord("village", Dimension.OVERWORLD, (s.x + 0.5, gy + 1.0, s.z + 0.5), (s.x - r - 4, s.z - r - 4, s.x + r + 4, s.z + r + 4), dict(s.attrs))

    def build() -> Blueprint:
        rng = random.Random(hash_ints(world.seed, "village", s.x, s.z))
        bp = Blueprint(world)
        huts = rng.randint(int(cfg["huts"][0]), int(cfg["huts"][1]))
        beds_left = rng.randint(int(cfg["beds"][0]), int(cfg["beds"][1]))
        spots = []
        for i in range(huts):
            ang = 2 * math.pi * i / huts + rng.random() * 0.4
            dist = rng.uniform(8, r - 4)
            spots.append((int(s.x + math.cos(ang) * dist), int(s.z + math.sin(ang) * dist)))
        for i, (hx, hz) in enumerate(spots):
            fy = _ground(world, hx, hz)
            bp.fill(hx - 2, fy - 3, hz - 2, hx + 2, fy, hz + 2, "minecraft:cobblestone")  # foundation
            bp.shell(hx - 2, fy, hz - 2, hx + 2, fy + 4, hz + 2, "minecraft:oak_planks")
            bp.fill(hx - 2, fy, hz - 2, hx + 2, fy, hz + 2, "minecraft:cobblestone")
            bp.fill(hx, fy + 1, hz - 2, hx, fy + 2, hz - 2, "minecraft:air")  # door gap (north side)
            if i == 0:
                bp.chest(hx + 1, fy + 1, hz + 1, roll_loot(rng, world.rules.table("loot")["village_blacksmith"]), rng)
                bp.put(hx - 1, fy + 1, hz + 1, "minecraft:furnace")
                bp.block_entities.append(BlockEntity("furnace", (hx - 1, fy + 1, hz + 1), new_furnace_data()))
            elif beds_left > 0:
                beds_left -= 1
                bp.bed(hx - 1, fy + 1, hz, 0)
        for k in range(rng.randint(int(cfg["hay_bales"][0]), int(cfg["hay_bales"][1]))):
            hx, hz = s.x + rng.randint(-4, 4), s.z + rng.randint(-4, 4)
            bp.put(hx, _ground(world, hx, hz) + 1, hz, "minecraft:hay_block")
        for _ in range(int(cfg["golems"])):
            bp.entity("iron_golem", (s.x + 0.5, _ground(world, s.x, s.z) + 1.0, s.z + 0.5), persistent=True)
        return bp

    return rec, build


def _shipwreck_plan(world: "SimWorld", s: OverworldStructure) -> tuple[StructureRecord, Callable[[], Blueprint]]:
    gy = _ground(world, s.x, s.z)
    buried = next((o for o in world.profile.overworld if o.kind == "buried_treasure"), None)
    rec = StructureRecord("shipwreck", Dimension.OVERWORLD, (s.x + 0.5, gy + 1.0, s.z + 0.5), (s.x - 9, s.z - 7, s.x + 9, s.z + 7), dict(s.attrs))

    def build() -> Blueprint:
        rng = random.Random(hash_ints(world.seed, "shipwreck", s.x, s.z))
        bp = Blueprint(world)
        wy = gy
        bp.fill(s.x - 8, wy - 3, s.z - 6, s.x + 8, wy, s.z + 6, "minecraft:water")
        bp.fill(s.x - 8, wy - 4, s.z - 6, s.x + 8, wy - 4, s.z + 6, "minecraft:sand")
        bp.fill(s.x - 8, wy + 1, s.z - 6, s.x + 8, wy + 6, s.z + 6, "minecraft:air")
        bp.shell(s.x - 5, wy - 2, s.z - 2, s.x + 5, wy + 2, s.z + 2, "minecraft:oak_planks")
        bp.fill(s.x - 4, wy + 2, s.z - 1, s.x + 4, wy + 2, s.z + 1, "minecraft:air")  # open deck
        loot = world.rules.table("loot")
        bp.chest(s.x - 3, wy - 1, s.z, roll_loot(rng, loot["shipwreck_supply"]), rng)
        bp.chest(s.x + 3, wy - 1, s.z, roll_loot(rng, loot["shipwreck_treasure"]), rng)
        stacks = []
        if buried is not None:
            stacks.append(SimStack("minecraft:filled_map", 1, "buried_treasure", extra={"target": (buried.x, buried.z)}))
        bp.chest(s.x, wy - 1, s.z, stacks, rng)
        return bp

    return rec, build


def _buried_plan(world: "SimWorld", s: OverworldStructure) -> tuple[StructureRecord, Callable[[], Blueprint]]:
    gy = _ground(world, s.x, s.z)
    rec = StructureRecord("buried_treasure", Dimension.OVERWORLD, (s.x + 0.5, gy - 2.0, s.z + 0.5), (s.x, s.z, s.x, s.z), dict(s.attrs))

    def build() -> Blueprint:
        rng = random.Random(hash_ints(world.seed, "buried", s.x, s.z))
        bp = Blueprint(world)
        bp.fill(s.x, gy - 1, s.z, s.x, gy, s.z, "minecraft:sand")
        bp.chest(s.x, gy - 2, s.z, roll_loot(rng, world.rules.table("loot")["buried_treasure"]), rng)
        return bp

    return rec, build


def _ruined_portal_plan(world: "SimWorld", s: OverworldStructure) -> tuple[StructureRecord, Callable[[], Blueprint]]:
    gy = _ground(world, s.x, s.z)
    rec = StructureRecord("ruined_portal", Dimension.OVERWORLD, (s.x + 0.5, gy + 1.0, s.z + 0.5), (s.x - 4, s.z - 4, s.x + 6, s.z + 4), dict(s.attrs))

    def build() -> Blueprint:
        rng = random.Random(hash_ints(world.seed, "ruined_portal", s.x, s.z))
        bp = Blueprint(world)
        bp.fill(s.x - 3, gy, s.z - 3, s.x + 5, gy, s.z + 3, "minecraft:netherrack")
        bp.fill(s.x - 3, gy + 1, s.z - 3, s.x + 5, gy + 6, s.z + 3, "minecraft:air")
        frame = [(s.x + i, gy + 1, s.z) for i in (1, 2)] + [(s.x + i, gy + 5, s.z) for i in (1, 2)] + [(s.x, gy + 1 + j, s.z) for j in (1, 2, 3)] + [(s.x + 3, gy + 1 + j, s.z) for j in (1, 2, 3)]
        keep = rng.randint(5, 8)
        rng.shuffle(frame)
        for (x, y, z) in frame[:keep]:
            bp.put(x, y, z, "minecraft:obsidian")
        bp.put(s.x - 2, gy + 1, s.z + 2, "minecraft:magma_block")
        bp.chest(s.x + 4, gy + 1, s.z + 2, ruined_portal_loot(rng, world.rules), rng)
        return bp

    return rec, build


def _lava_pool_plan(world: "SimWorld", s: OverworldStructure) -> tuple[StructureRecord, Callable[[], Blueprint]]:
    a, b = s.attrs.get("size", (4, 4))
    gy = _ground(world, s.x, s.z)
    rec = StructureRecord("lava_pool", Dimension.OVERWORLD, (s.x + a / 2, gy + 0.0, s.z + b / 2), (s.x - 2, s.z - 2, s.x + a + 2, s.z + b + 2), {**s.attrs, "sources": a * b})

    def build() -> Blueprint:
        bp = Blueprint(world)
        bp.fill(s.x - 2, gy - 2, s.z - 2, s.x + a + 1, gy, s.z + b + 1, "minecraft:stone")
        bp.fill(s.x - 2, gy + 1, s.z - 2, s.x + a + 1, gy + 5, s.z + b + 1, "minecraft:air")
        bp.fill(s.x, gy, s.z, s.x + a - 1, gy, s.z + b - 1, "minecraft:lava")
        return bp

    return rec, build


# --- stronghold ---------------------------------------------------------------------------------------------------


def _build_stronghold(world: "SimWorld", plan: StrongholdPlan, layout: StrongholdLayout) -> Blueprint:
    rng = random.Random(hash_ints(world.seed, "stronghold.build", plan.index))
    bp = Blueprint(world)
    loot = world.rules.table("loot")
    for room in layout.rooms:
        x0, y0, z0, x1, y1, z1 = layout.room_box(room)
        bp.shell(x0, y0, z0, x1, y1, z1, "minecraft:stone_bricks")
        cx, cz = (x0 + x1) // 2, (z0 + z1) // 2
        if room.kind == "library":
            for x in range(x0 + 1, x1):
                for y in range(y0 + 1, y1):
                    bp.put(x, y, z0 + 1, "minecraft:bookshelf")
                    bp.put(x, y, z1 - 1, "minecraft:bookshelf")
        elif room.kind == "prison":
            bp.fill(x0 + 1, y0 + 1, cz, x1 - 1, y0 + 3, cz, "minecraft:iron_bars")
            bp.fill(cx, y0 + 1, cz, cx, y0 + 2, cz, "minecraft:air")
        elif room.kind == "fountain":
            bp.put(cx, y0 + 1, cz, "minecraft:stone_bricks")
            bp.put(cx, y0 + 2, cz, "minecraft:water")
        elif room.kind == "chest_corridor":
            bp.chest(x0 + 1, y0 + 1, z0 + 1, roll_loot(rng, loot["stronghold_corridor"]), rng)
        elif room.kind == "portal_room":
            _portal_room(bp, plan, x0, y0, z0, x1, y1, z1)
        if room.kind != "portal_room" and rng.random() < 0.3:
            bp.put(x0 + 1 + rng.randrange(max(1, x1 - x0 - 1)), y0, z0 + 1 + rng.randrange(max(1, z1 - z0 - 1)), "minecraft:mossy_stone_bricks")
    for room in layout.rooms:
        if room.parent is None:
            continue
        parent = layout.rooms[room.parent]
        a = layout.room_box(parent)
        b = layout.room_box(room)
        dx, dz = room.cell[0] - parent.cell[0], room.cell[1] - parent.cell[1]
        oy0, oy1 = a[1] + 1, a[1] + 3
        if dx != 0:
            wx0, wx1 = (a[3], b[0]) if dx > 0 else (b[3], a[0])
            mz = (a[2] + a[5]) // 2
            bp.fill(min(wx0, wx1), oy0, mz - 1, max(wx0, wx1), oy1, mz + 1, "minecraft:air")
        else:
            wz0, wz1 = (a[5], b[2]) if dz > 0 else (b[5], a[2])
            mx = (a[0] + a[3]) // 2
            bp.fill(mx - 1, oy0, min(wz0, wz1), mx + 1, oy1, max(wz0, wz1), "minecraft:air")
    return bp


def _portal_room(bp: Blueprint, plan: StrongholdPlan, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int) -> None:
    cx, cz = (x0 + x1) // 2, (z0 + z1) // 2
    bp.fill(x0 + 1, y0 + 1, z0 + 1, x1 - 1, y0 + 1, z1 - 1, "minecraft:stone_bricks")  # raised platform
    bp.fill(cx - 1, y0 + 1, cz - 1, cx + 1, y0 + 1, cz + 1, "minecraft:lava")  # pool under the portal
    frames = [(cx + i, cz - 2, 0) for i in (-1, 0, 1)] + [(cx + i, cz + 2, 2) for i in (-1, 0, 1)] + [(cx - 2, cz + i, 3) for i in (-1, 0, 1)] + [(cx + 2, cz + i, 1) for i in (-1, 0, 1)]
    for k, (fx, fz, facing) in enumerate(frames):
        meta = facing | (META_EYE if plan.prefilled[k] else 0)
        bp.put(fx, y0 + 2, fz, "minecraft:end_portal_frame", meta)
    if all(plan.prefilled):
        bp.fill(cx - 1, y0 + 2, cz - 1, cx + 1, y0 + 2, cz + 1, "minecraft:end_portal")
    bp.spawner(cx, y0 + 2, z1 - 1, "silverfish")
    bp.put(cx, y0 + 1, z0 + 1, "minecraft:stone_bricks")


# --- Nether builders --------------------------------------------------------------------------------------------


def _bastion_plan(world: "SimWorld", reg: NetherRegion) -> tuple[StructureRecord, Callable[[], Blueprint]]:
    cfg = world.rules.table("bastion")
    tcfg = cfg[reg.bastion_type]
    half = int(cfg["footprint"]) // 2
    ng = world.nether_gen
    base = max(ng.lava_sea + 2, min(ng.floor_at(reg.x, reg.z), 70))
    rec = StructureRecord(
        "bastion",
        Dimension.NETHER,
        (reg.x + 0.5, float(base), reg.z + 0.5),
        (reg.x - half - 2, reg.z - half - 2, reg.x + half + 2, reg.z + half + 2),
        {"bastion_type": reg.bastion_type, "signal_entities": int(tcfg["signal_entities"]), "region": (reg.rx, reg.rz)},
    )

    def build() -> Blueprint:
        rng = random.Random(hash_ints(world.seed, "bastion", reg.rx, reg.rz))
        bp = Blueprint(world)
        x, z, y = reg.x, reg.z, base
        H = int(cfg["wall_height"])
        bp.fill(x - half, y - 3, z - half, x + half, y - 1, z + half, "minecraft:blackstone")
        bp.fill(x - half, y, z - half, x + half, y + H + 4, z + half, "minecraft:air")
        gold_cells: list[tuple[int, int, int]] = []
        btype = reg.bastion_type
        if btype == "bridge":
            for tx in (x - half + 5, x + half - 5):
                bp.shell(tx - 4, y, z - 4, tx + 4, y + H, z + 4, "minecraft:polished_blackstone_bricks")
            bp.fill(x - half + 9, y + 8, z - 1, x + half - 9, y + 8, z + 1, "minecraft:blackstone")
            # chalice: 4x4 gold on a pedestal outside the east rampart, chalice_height up
            ch = int(tcfg["chalice_height"])
            px0 = x + half - 3
            bp.fill(px0, y, z - 2, px0 + 3, y + ch - 1, z + 1, "minecraft:blackstone")
            n = int(world.rules.bastion_gold["bridge_chalice"])
            k = 0
            for gx in range(px0, px0 + 4):
                for gz in range(z - 2, z + 2):
                    if k < n:
                        gold_cells.append((gx, y + ch, gz))
                        k += 1
            while k < n:
                gold_cells.append((px0 + (k % 4), y + ch + 1, z - 2 + (k // 4) % 4))
                k += 1
        elif btype in ("housing", "treasure"):
            bp.shell(x - half + 2, y, z - half + 2, x + half - 2, y + H, z + half - 2, "minecraft:polished_blackstone_bricks")
            for i in range(4):
                gx = x - half + 2 + i * (2 * half - 4) // 3
                bp.fill(gx, y + 1, z - half + 2, gx, y + 3, z - half + 2, "minecraft:air")
            if btype == "housing":
                lo, hi = world.rules.bastion_gold["housing"]
                count = rng.randint(int(lo), int(hi))
            else:
                spots = int(tcfg["rampart_spots"])
                count = sum(1 for _ in range(spots) if rng.random() < float(tcfg["rampart_spot_p"]))
                # treasure room: lava, magma, gold and a (magma cube) spawner in the centre
                bp.fill(x - 4, y, z - 4, x + 4, y, z + 4, "minecraft:magma_block")
                bp.fill(x - 2, y, z - 2, x + 2, y, z + 2, "minecraft:lava")
                bp.fill(x - 1, y + 1, z - 1, x + 1, y + 1, z + 1, "minecraft:gold_block")
                bp.spawner(x + 3, y + 1, z + 3, "magma_cube")
            perim = []
            for gx in range(x - half + 3, x + half - 2, 3):
                perim += [(gx, y + 1 + (gx % 3), z - half + 2), (gx, y + 1 + (gx % 2), z + half - 2)]
            rng.shuffle(perim)
            gold_cells += perim[:count]
        else:  # stables
            bp.shell(x - half + 2, y, z - half + 2, x + half - 2, y + H, z + half - 2, "minecraft:polished_blackstone_bricks")
            bp.fill(x - half + 2, y + 1, z - 1, x - half + 2, y + 3, z + 1, "minecraft:air")
            lo, hi = tcfg["gold"]
            for i in range(rng.randint(int(lo), int(hi))):
                gold_cells.append((x - 6 + i * 3, y - 1, z + 6))
        for (gx, gy, gz) in gold_cells:
            bp.put(gx, gy, gz, "minecraft:gold_block")
        rec.attrs["gold_blocks"] = len(gold_cells)
        rec.attrs["gold_cells"] = sorted(gold_cells)
        for i in range(int(tcfg["chests"])):
            bp.chest(x - 6 + i * 4, y, z - 6, roll_loot(rng, world.rules.table("loot")["bastion_generic"]), rng)
        baby_p = world.rules.num("piglin.baby_fraction")
        npig = rng.randint(int(tcfg["piglins"][0]), int(tcfg["piglins"][1]))
        for i in range(npig):
            px, pz = x + rng.randint(-half + 4, half - 4), z + rng.randint(-half + 4, half - 4)
            bp.entity("piglin", (px + 0.5, float(y), pz + 0.5), persistent=True, baby=rng.random() < baby_p, home=(x, z))
        for i in range(rng.randint(int(tcfg["hoglins"][0]), int(tcfg["hoglins"][1]))):
            px, pz = x + rng.randint(-half + 4, half - 4), z + rng.randint(-half + 4, half - 4)
            bp.entity("hoglin", (px + 0.5, float(y), pz + 0.5), persistent=True)
        rec.attrs["piglins"] = npig
        return bp

    return rec, build


def _fortress_plan(world: "SimWorld", reg: NetherRegion) -> tuple[StructureRecord, Callable[[], Blueprint]]:
    cfg = world.rules.table("fortress")
    rng0 = random.Random(hash_ints(world.seed, "fortress.plan", reg.rx, reg.rz))
    by = rng0.randint(int(cfg["bridge_y"][0]), int(cfg["bridge_y"][1]))
    along_x = rng0.random() < 0.5
    L = int(cfg["length"]) // 2
    w = int(cfg["width"]) // 2
    x, z = reg.x, reg.z
    bbox = (x - L - 6, z - w - 6, x + L + 6, z + w + 6) if along_x else (x - w - 6, z - L - 6, x + w + 6, z + L + 6)
    nsp = rng0.randint(int(cfg["spawners"][0]), int(cfg["spawners"][1]))
    sp_offsets = [0] + ([L // 2 * (1 if rng0.random() < 0.5 else -1)] if nsp > 1 else [])
    spawners = [((x + o, by + 1, z) if along_x else (x, by + 1, z + o)) for o in sp_offsets]
    rec = StructureRecord("fortress", Dimension.NETHER, (x + 0.5, float(by + 1), z + 0.5), bbox, {"bridge_y": by, "along_x": along_x, "spawners": spawners, "region": (reg.rx, reg.rz)})

    def build() -> Blueprint:
        rng = random.Random(hash_ints(world.seed, "fortress", reg.rx, reg.rz))
        bp = Blueprint(world)

        def P(a: int, b: int) -> tuple[int, int]:  # (along, across) -> (x, z)
            return (x + a, z + b) if along_x else (x + b, z + a)

        roofed: set[int] = set()
        seg = 0
        for a in range(-L, L + 1, 8):
            if rng.random() < float(cfg["roofed_fraction"]) and all(abs(a + k - o) > 6 for o in sp_offsets for k in range(8)):
                roofed.update(range(a, a + 8))
            seg += 1
        for a in range(-L, L + 1):
            for b in range(-w - 2, w + 3):
                wx, wz = P(a, b)
                for yy in range(by + 1, by + 7):
                    bp.put(wx, yy, wz, "minecraft:air")
            for b in range(-w, w + 1):
                wx, wz = P(a, b)
                bp.put(wx, by, wz, "minecraft:nether_bricks")
            for b in (-w, w):
                wx, wz = P(a, b)
                bp.put(wx, by + 1, wz, "minecraft:nether_bricks")
                if a in roofed:
                    bp.put(wx, by + 2, wz, "minecraft:nether_bricks")
                    bp.put(wx, by + 3, wz, "minecraft:nether_bricks")
            if a in roofed:
                for b in range(-w, w + 1):
                    wx, wz = P(a, b)
                    bp.put(wx, by + 4, wz, "minecraft:nether_bricks")
            if a % 16 == 0:
                wx, wz = P(a, 0)
                for yy in range(max(1, by - 40), by):
                    bp.put(wx, yy, wz, "minecraft:nether_bricks")
        for (sx, sy, sz) in spawners:
            for dx in range(-4, 5):
                for dz in range(-4, 5):
                    bp.put(sx + dx, by, sz + dz, "minecraft:nether_bricks")
                    for yy in range(by + 1, by + 7):
                        bp.put(sx + dx, yy, sz + dz, "minecraft:air")
            bp.spawner(sx, sy, sz, "blaze")
        for i in range(rng.randint(int(cfg["wither_skeletons"][0]), int(cfg["wither_skeletons"][1]))):
            a = rng.choice(sorted(roofed)) if roofed else rng.randint(-L, L)
            wx, wz = P(a, 0)
            bp.entity("wither_skeleton", (wx + 0.5, float(by + 1), wz + 0.5), persistent=True)
        return bp

    return rec, build
