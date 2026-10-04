"""Toy terrain generators for the three dimensions (vectorised numpy, deterministic).

They are not Minecraft's generators. They reproduce the properties the route depends on:

Overworld: rolling heightmap terrain around sea level with plains / forest / desert /
taiga, trees, gravel and dirt pockets, coal / iron (fact ``ore.iron_y_range``) / gold
veins, worm caves flooded with lava below the fact ``caves.lava_flood_y_range`` top, and
bedrock at the bottom.

Nether: a netherrack mass with one open cavern band (floor and ceiling heightmaps), the
lava sea below the fact ``nether.lava_sea_y``, five biomes (nether wastes, soul sand
valley, crimson forest, warped forest, basalt deltas) with their surface blocks, warped
fungus trees, nether gold ore veins and hidden single lava sources inside netherrack.

End: a dome-shaped end-stone island, the ten obsidian spikes on the fact ring radius
(caged tops at the fact heights), the bedrock fountain, and the arrival platform area
shaped by the seed's arrival kind (open / gap / overhang / buried).

Each generator exposes its column functions (``height_at``, ``biome_at``, ...) so
structure planners can place things before chunks exist.
"""

import math
from typing import Any

import numpy as np

from .registry import BlockRegistry
from .rng import fbm_2d, hash_ints, value_noise_2d
from .rules import SimRules

__all__ = ["EndGen", "NetherGen", "OverworldGen", "OW_BIOMES", "NETHER_BIOMES"]

OW_BIOMES = ("plains", "forest", "desert", "taiga")
NETHER_BIOMES = ("nether_wastes", "soul_sand_valley", "crimson_forest", "warped_forest", "basalt_deltas")


def _chunk_grid(cx: int, cz: int) -> tuple[np.ndarray, np.ndarray]:
    xs = np.arange(16, dtype=np.float64) + cx * 16
    zs = np.arange(16, dtype=np.float64) + cz * 16
    gz, gx = np.meshgrid(zs, xs, indexing="ij")  # [z, x]
    return gx, gz


def _pick_by_shares(u: np.ndarray, names: tuple[str, ...], shares: dict[str, float]) -> np.ndarray:
    """Map uniform values to indices into ``names`` by cumulative shares."""
    cum = np.cumsum([float(shares[n]) for n in names])
    cum = cum / cum[-1]
    return np.searchsorted(cum, u, side="right").clip(0, len(names) - 1)


class OverworldGen:
    def __init__(self, seed: int, rules: SimRules, blocks: BlockRegistry) -> None:
        self.seed = seed
        self.rules = rules
        self.b = blocks
        p = rules.table("worldgen.overworld")
        self.p = p
        self.height = int(p["height"])
        self.sea = int(p["sea_level"])
        iron = rules.value("ore.iron_y_range")
        lava = rules.value("caves.lava_flood_y_range")
        self.iron_y = (int(iron[0]), int(iron[1]))
        self.lava_cave_top = int(lava[1])
        self._cave_cache: dict[tuple[int, int], list[tuple[float, float, float, float]]] = {}
        ids = self.b.id
        self.AIR, self.STONE, self.DIRT, self.GRASS = ids("minecraft:air"), ids("minecraft:stone"), ids("minecraft:dirt"), ids("minecraft:grass_block")
        self.SAND, self.GRAVEL, self.BEDROCK = ids("minecraft:sand"), ids("minecraft:gravel"), ids("minecraft:bedrock")
        self.WATER, self.LAVA = ids("minecraft:water"), ids("minecraft:lava")
        self.ORES = {
            "coal": ids("minecraft:coal_ore"),
            "iron": ids("minecraft:iron_ore"),
            "gold": ids("minecraft:gold_ore"),
            "gravel": self.GRAVEL,
            "dirt": self.DIRT,
        }
        self.LOGS = {"oak": ids("minecraft:oak_log"), "birch": ids("minecraft:birch_log"), "spruce": ids("minecraft:spruce_log")}
        self.LEAVES = {"oak": ids("minecraft:oak_leaves"), "birch": ids("minecraft:birch_leaves"), "spruce": ids("minecraft:spruce_leaves")}

    # -- column functions -----------------------------------------------------------------------------------------
    def heights(self, gx: np.ndarray, gz: np.ndarray) -> np.ndarray:
        p = self.p
        n = fbm_2d(hash_ints(self.seed, "ow.height"), gx, gz, (p["hill_scale"], p["detail_scale"]), (1.0, 0.35))
        biome = self.biomes(gx, gz)
        amp = np.where(biome == 2, p["amplitude"] * 0.4, p["amplitude"])  # deserts are flatter
        h = p["base_height"] + (n - 0.5) * 2.0 * amp
        return np.floor(h).astype(np.int64)

    def biomes(self, gx: np.ndarray, gz: np.ndarray) -> np.ndarray:
        u = value_noise_2d(hash_ints(self.seed, "ow.biome"), gx, gz, float(self.p["biome_scale"]))
        u = np.clip((u - 0.15) / 0.7, 0.0, 0.999999)  # spread the noise's centre-heavy distribution
        return _pick_by_shares(u, OW_BIOMES, self.p["biomes"])

    def height_at(self, x: float, z: float) -> int:
        """Terrain top (highest solid block y) at a column, before structures."""
        return int(self.heights(np.array([[math.floor(x)]], float), np.array([[math.floor(z)]], float))[0, 0])

    def biome_at(self, x: float, z: float) -> str:
        return OW_BIOMES[int(self.biomes(np.array([[math.floor(x)]], float), np.array([[math.floor(z)]], float))[0, 0])]

    # -- generation ---------------------------------------------------------------------------------------------------
    def generate(self, blocks: np.ndarray, meta: np.ndarray, cx: int, cz: int) -> None:
        gx, gz = _chunk_grid(cx, cz)
        h = self.heights(gx, gz)  # [z, x]
        biome = self.biomes(gx, gz)
        H = self.height
        ys = np.arange(H).reshape(H, 1, 1)
        hh = h.reshape(1, 16, 16)
        dirt_depth = int(self.p["dirt_depth"])
        blocks[:] = self.AIR
        blocks[ys <= hh] = self.STONE
        top_layer = (ys > hh - dirt_depth) & (ys <= hh)
        desert = (biome == 2).reshape(1, 16, 16)
        underwater = (hh < self.sea)
        beach = (hh <= self.sea + 1)
        sandy = desert | beach
        blocks[top_layer & sandy] = self.SAND
        blocks[top_layer & ~sandy] = self.DIRT
        surf = (ys == hh) & ~sandy
        blocks[surf & ~underwater] = self.GRASS
        blocks[surf & underwater] = self.DIRT
        # water to sea level
        blocks[(ys > hh) & (ys <= self.sea)] = self.WATER
        rng = np.random.default_rng(hash_ints(self.seed, "ow.chunk", cx, cz) & 0xFFFFFFFF)
        # bedrock
        btop = int(self.p["bedrock_top"])
        blocks[0] = self.BEDROCK
        for y in range(1, btop + 1):
            mask = rng.random((16, 16)) < (btop + 1 - y) / (btop + 1)
            blocks[y][mask] = self.BEDROCK
        self._ores(blocks, rng, h)
        self._caves(blocks, cx, cz, h)
        self._trees(blocks, rng, h, biome)

    def _ores(self, blocks: np.ndarray, rng: np.random.Generator, h: np.ndarray) -> None:
        veins: dict[str, list[Any]] = dict(self.p["ore_veins"])
        for kind, spec in veins.items():
            count, size = int(spec[0]), int(spec[1])
            if kind == "iron":
                lo, hi = self.iron_y
            else:
                lo, hi = int(spec[2]), int(spec[3])
            ore = self.ORES[kind]
            for _ in range(count):
                x, z = int(rng.integers(0, 16)), int(rng.integers(0, 16))
                y = int(rng.integers(lo, hi + 1))
                for _ in range(size):
                    if 0 <= y < self.height and blocks[y, z, x] == self.STONE and lo <= y <= hi:
                        blocks[y, z, x] = ore
                    axis = int(rng.integers(0, 3))
                    step = 1 if rng.random() < 0.5 else -1
                    if axis == 0:
                        x = min(15, max(0, x + step))
                    elif axis == 1:
                        y += step
                    else:
                        z = min(15, max(0, z + step))

    def _cave_path(self, sx: int, sz: int) -> list[tuple[float, float, float, float]]:
        key = (sx, sz)
        c = self._cave_cache.get(key)
        if c is not None:
            return c
        r = np.random.default_rng(hash_ints(self.seed, "ow.cave", sx, sz) & 0xFFFFFFFF)
        pts: list[tuple[float, float, float, float]] = []
        if r.random() < float(self.p["cave_chance_per_chunk"]):
            x = sx * 16 + r.random() * 16
            z = sz * 16 + r.random() * 16
            ylo, yhi = self.p["cave_y"]
            y = ylo + r.random() * (yhi - ylo)
            yaw = r.random() * 2 * math.pi
            pitch = (r.random() - 0.5) * 0.6
            n = int(r.integers(int(self.p["cave_length"][0]), int(self.p["cave_length"][1]) + 1))
            rlo, rhi = self.p["cave_radius"]
            ox, oz = x, z
            for _ in range(n):
                rad = rlo + r.random() * (rhi - rlo)
                pts.append((x, y, z, rad))
                yaw += (r.random() - 0.5) * 0.5
                pitch = max(-0.7, min(0.7, pitch + (r.random() - 0.5) * 0.3))
                x += math.cos(yaw) * math.cos(pitch)
                z += math.sin(yaw) * math.cos(pitch)
                y += math.sin(pitch)
                if abs(x - ox) > 44 or abs(z - oz) > 44 or y < 4 or y > 70:
                    break
        self._cave_cache[key] = pts
        return pts

    def _caves(self, blocks: np.ndarray, cx: int, cz: int, h: np.ndarray) -> None:
        x0, z0 = cx * 16, cz * 16
        for sx in range(cx - 3, cx + 4):
            for sz in range(cz - 3, cz + 4):
                for (px, py, pz, rad) in self._cave_path(sx, sz):
                    if px + rad < x0 or px - rad > x0 + 16 or pz + rad < z0 or pz - rad > z0 + 16:
                        continue
                    xlo, xhi = max(0, int(px - rad) - x0), min(15, int(px + rad) - x0)
                    zlo, zhi = max(0, int(pz - rad) - z0), min(15, int(pz + rad) - z0)
                    ylo, yhi = max(1, int(py - rad)), min(self.height - 1, int(py + rad))
                    for y in range(ylo, yhi + 1):
                        for z in range(zlo, zhi + 1):
                            for x in range(xlo, xhi + 1):
                                dx, dy, dz = x + x0 + 0.5 - px, y + 0.5 - py, z + z0 + 0.5 - pz
                                if dx * dx + dy * dy * 1.6 + dz * dz > rad * rad:
                                    continue
                                b = blocks[y, z, x]
                                if b == self.BEDROCK or b == self.WATER:
                                    continue
                                if y >= h[z, x] - 1 and h[z, x] < self.sea + 2:
                                    continue  # never open caves under water / at the shore
                                if y > h[z, x] - 4 and blocks[min(self.height - 1, y + 1), z, x] == self.WATER:
                                    continue
                                blocks[y, z, x] = self.LAVA if y <= self.lava_cave_top else self.AIR

    def _trees(self, blocks: np.ndarray, rng: np.random.Generator, h: np.ndarray, biome: np.ndarray) -> None:
        per = self.p["trees_per_chunk"]
        b0 = OW_BIOMES[int(biome[8, 8])]
        lam = float(per[b0])
        n = int(rng.poisson(lam)) if lam > 0 else 0
        for _ in range(n):
            x, z = int(rng.integers(2, 14)), int(rng.integers(2, 14))
            ground = int(h[z, x])
            if ground < self.sea or blocks[ground, z, x] != self.GRASS:
                continue
            kind = "spruce" if OW_BIOMES[int(biome[z, x])] == "taiga" else ("birch" if rng.random() < 0.3 else "oak")
            th = int(rng.integers(4, 7))
            top = ground + th
            if top + 2 >= self.height:
                continue
            leaves = self.LEAVES[kind]
            for ly in range(top - 2, top + 2):
                rad = 2 if ly < top else 1
                for dz in range(-rad, rad + 1):
                    for dx in range(-rad, rad + 1):
                        if abs(dx) == rad and abs(dz) == rad and rng.random() < 0.5:
                            continue
                        if blocks[ly, z + dz, x + dx] == self.AIR:
                            blocks[ly, z + dz, x + dx] = leaves
            for y in range(ground + 1, top + 1):
                blocks[y, z, x] = self.LOGS[kind]
            blocks[ground, z, x] = self.DIRT


class NetherGen:
    def __init__(self, seed: int, rules: SimRules, blocks: BlockRegistry) -> None:
        self.seed = seed
        self.rules = rules
        self.b = blocks
        p = rules.table("worldgen.nether")
        self.p = p
        self.height = int(p["height"])
        self.lava_sea = int(rules.num("nether.lava_sea_y"))
        ids = blocks.id
        self.AIR, self.NETHERRACK, self.BEDROCK, self.LAVA = ids("minecraft:air"), ids("minecraft:netherrack"), ids("minecraft:bedrock"), ids("minecraft:lava")
        self.SURFACE = {
            "nether_wastes": self.NETHERRACK,
            "soul_sand_valley": ids("minecraft:soul_sand"),
            "crimson_forest": ids("minecraft:crimson_nylium"),
            "warped_forest": ids("minecraft:warped_nylium"),
            "basalt_deltas": ids("minecraft:basalt"),
        }
        self.GOLD = ids("minecraft:nether_gold_ore")
        self.STEM, self.WART, self.FUNGUS = ids("minecraft:warped_stem"), ids("minecraft:warped_wart_block"), ids("minecraft:warped_fungus")
        self.MAGMA = ids("minecraft:magma_block")

    def floors(self, gx: np.ndarray, gz: np.ndarray) -> np.ndarray:
        p = self.p
        n = fbm_2d(hash_ints(self.seed, "nether.floor"), gx, gz, (p["floor_scale"], p["floor_scale"] / 3), (1.0, 0.3))
        return np.floor(p["floor_base"] + (n - 0.5) * 2.0 * p["floor_amplitude"]).astype(np.int64)

    def ceilings(self, gx: np.ndarray, gz: np.ndarray, floors: np.ndarray) -> np.ndarray:
        lo, hi = self.p["ceiling_gap"]
        n = value_noise_2d(hash_ints(self.seed, "nether.ceiling"), gx, gz, float(self.p["ceiling_scale"]))
        return np.maximum(floors + lo, floors + lo + np.floor(n * (hi - lo))).astype(np.int64)

    def biomes(self, gx: np.ndarray, gz: np.ndarray) -> np.ndarray:
        cell = float(self.p["biome_cell"])
        bx = np.floor(gx / cell).astype(np.int64)
        bz = np.floor(gz / cell).astype(np.int64)
        # jittered cells: blend the cell value with a warp so borders are not axis-aligned
        warp = value_noise_2d(hash_ints(self.seed, "nether.warp"), gx, gz, cell / 3.0)
        bx = np.floor((gx + (warp - 0.5) * cell * 0.6) / cell).astype(np.int64)
        bz = np.floor((gz + (warp - 0.5) * cell * 0.6) / cell).astype(np.int64)
        with np.errstate(over="ignore"):
            hsh = (bx.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)) ^ (bz.astype(np.uint64) * np.uint64(0xC2B2AE3D27D4EB4F)) ^ np.uint64(hash_ints(self.seed, "nether.biome") & ((1 << 64) - 1))
            hsh = (hsh ^ (hsh >> np.uint64(29))) * np.uint64(0xBF58476D1CE4E5B9)
            hsh = hsh ^ (hsh >> np.uint64(32))
        u = (hsh >> np.uint64(11)).astype(np.float64) / float(1 << 53)
        return _pick_by_shares(u, NETHER_BIOMES, self.p["biomes"])

    def biome_at(self, x: float, z: float) -> str:
        return NETHER_BIOMES[int(self.biomes(np.array([[math.floor(x)]], float), np.array([[math.floor(z)]], float))[0, 0])]

    def floor_at(self, x: float, z: float) -> int:
        """Feet height on the cavern floor at a column (the floor block is at ``floor - 1``)."""
        return int(self.floors(np.array([[math.floor(x)]], float), np.array([[math.floor(z)]], float))[0, 0])

    def ceiling_at(self, x: float, z: float) -> int:
        gx, gz = np.array([[math.floor(x)]], float), np.array([[math.floor(z)]], float)
        return int(self.ceilings(gx, gz, self.floors(gx, gz))[0, 0])

    def generate(self, blocks: np.ndarray, meta: np.ndarray, cx: int, cz: int) -> None:
        gx, gz = _chunk_grid(cx, cz)
        f = self.floors(gx, gz)
        c = self.ceilings(gx, gz, f)
        biome = self.biomes(gx, gz)
        H = self.height
        ys = np.arange(H).reshape(H, 1, 1)
        ff, cc = f.reshape(1, 16, 16), c.reshape(1, 16, 16)
        blocks[:] = self.NETHERRACK
        cavern = (ys >= ff) & (ys < cc)
        blocks[cavern] = self.AIR
        blocks[cavern & (ys < self.lava_sea)] = self.LAVA
        rng = np.random.default_rng(hash_ints(self.seed, "nether.chunk", cx, cz) & 0xFFFFFFFF)
        for i, name in enumerate(NETHER_BIOMES):
            sel = (biome == i).reshape(1, 16, 16) & (ys == ff - 1) & (ff - 1 >= self.lava_sea)
            blocks[sel] = self.SURFACE[name]
            if name == "soul_sand_valley":
                blocks[(biome == i).reshape(1, 16, 16) & (ys == ff - 2)] = self.SURFACE[name]
        bb = int(self.p["bedrock_bottom"])
        bt = int(self.p["bedrock_top"])
        blocks[0] = self.BEDROCK
        blocks[H - 1] = self.BEDROCK
        for y in range(1, bb + 1):
            blocks[y][rng.random((16, 16)) < (bb + 1 - y) / (bb + 1)] = self.BEDROCK
        for y in range(bt, H - 1):
            blocks[y][rng.random((16, 16)) < (y - bt + 1) / (H - bt)] = self.BEDROCK
        # gold veins (netherrack only)
        cnt, size, lo, hi = self.p["gold_veins"]
        for _ in range(int(cnt)):
            x, z, y = int(rng.integers(0, 16)), int(rng.integers(0, 16)), int(rng.integers(int(lo), int(hi) + 1))
            for _ in range(int(size)):
                if 0 < y < H and blocks[y, z, x] == self.NETHERRACK:
                    blocks[y, z, x] = self.GOLD
                axis = int(rng.integers(0, 3))
                step = 1 if rng.random() < 0.5 else -1
                if axis == 0:
                    x = min(15, max(0, x + step))
                elif axis == 1:
                    y += step
                else:
                    z = min(15, max(0, z + step))
        # hidden single lava sources embedded in netherrack walls
        for _ in range(int(rng.poisson(float(self.p["hidden_lava_per_chunk"])))):
            x, z = int(rng.integers(1, 15)), int(rng.integers(1, 15))
            y = int(rng.integers(int(f[z, x]) - 6, int(c[z, x]) + 6))
            if 0 < y < H - 1 and blocks[y, z, x] == self.NETHERRACK:
                blocks[y, z, x] = self.LAVA
        # basalt deltas: magma and lava holes on the floor
        delta = NETHER_BIOMES.index("basalt_deltas")
        for _ in range(6):
            x, z = int(rng.integers(0, 16)), int(rng.integers(0, 16))
            if biome[z, x] == delta:
                y = int(f[z, x]) - 1
                if self.lava_sea <= y < H:
                    blocks[y, z, x] = self.LAVA if rng.random() < 0.5 else self.MAGMA
        # warped forest trees
        warped = NETHER_BIOMES.index("warped_forest")
        if biome[8, 8] == warped:
            for _ in range(int(rng.poisson(float(self.p["warped_trees_per_chunk"])))):
                x, z = int(rng.integers(2, 14)), int(rng.integers(2, 14))
                ground = int(f[z, x])
                if biome[z, x] != warped or ground - 1 < self.lava_sea:
                    continue
                th = int(rng.integers(4, 8))
                if ground + th + 1 >= int(c[z, x]):
                    continue
                for y in range(ground, ground + th):
                    blocks[y, z, x] = self.STEM
                top = ground + th
                for dz in range(-2, 3):
                    for dx in range(-2, 3):
                        if abs(dx) + abs(dz) <= 3 and blocks[top, z + dz, x + dx] == self.AIR:
                            blocks[top, z + dz, x + dx] = self.WART
            for _ in range(3):
                x, z = int(rng.integers(0, 16)), int(rng.integers(0, 16))
                y = int(f[z, x])
                if biome[z, x] == warped and y < H and blocks[y, z, x] == self.AIR and y - 1 >= self.lava_sea:
                    blocks[y, z, x] = self.FUNGUS


class EndGen:
    """The main island, spikes, fountain and the arrival-platform situation."""

    def __init__(self, seed: int, rules: SimRules, blocks: BlockRegistry, arrival: dict[str, Any]) -> None:
        self.seed = seed
        self.rules = rules
        self.b = blocks
        p = rules.table("worldgen.end")
        self.p = p
        self.height = int(p["height"])
        self.arrival = dict(arrival)
        ids = blocks.id
        self.AIR, self.END_STONE, self.OBSIDIAN, self.BEDROCK = ids("minecraft:air"), ids("minecraft:end_stone"), ids("minecraft:obsidian"), ids("minecraft:bedrock")
        self.BARS = ids("minecraft:iron_bars")
        (px, py, pz), _ = rules.end_platform
        self.platform = (int(math.floor(px)), int(math.floor(py)) - 1, int(math.floor(pz)))  # obsidian floor block
        pil = rules.end_pillars
        self.pillar_ring = float(pil["ring_radius"])
        self.caged_tops = tuple(int(v) for v in pil["caged_tops_y"])
        n = int(pil["count"])
        rng = np.random.default_rng(hash_ints(seed, "end.pillars") & 0xFFFFFFFF)
        heights = [int(p["pillar_base_height"]) + int(p["pillar_height_step"]) * i for i in range(n)]
        radii = list(p["pillar_radii"])
        order = rng.permutation(n)
        self.pillars: list[dict[str, Any]] = []
        for i in range(n):
            ang = 2 * math.pi * i / n
            x = int(round(self.pillar_ring * math.cos(ang)))
            z = int(round(self.pillar_ring * math.sin(ang)))
            k = int(order[i])
            top = heights[k]
            self.pillars.append({"x": x, "z": z, "top": top, "radius": int(radii[k]), "caged": top in self.caged_tops})
        f = p["fountain"]
        self.fountain = (int(f["center"][0]), int(f["center"][1]), int(f["center"][2]))
        self.island_radius = float(p["island_radius"])
        if self.arrival.get("kind") == "gap":
            self.island_radius = self.platform[0] - 3 - float(self.arrival.get("gap", 25))

    def surface_at(self, x: float, z: float) -> int | None:
        """Top end-stone y of the island at a column (None over the void), ignoring arrival edits."""
        r = math.hypot(x, z)
        if r > self.island_radius:
            return None
        return int(self._top(np.array([r]))[0])

    def _top(self, r: np.ndarray) -> np.ndarray:
        cy = float(self.p["surface_y_center"])
        return np.floor(np.where(r < 15, cy, cy - (r - 15) * (cy - self.platform[1]) / max(1.0, 100 - 15))).astype(np.int64)

    def generate(self, blocks: np.ndarray, meta: np.ndarray, cx: int, cz: int) -> None:
        gx, gz = _chunk_grid(cx, cz)
        r = np.hypot(gx, gz)
        top = self._top(r)
        thick = float(self.p["thickness"])
        frac = np.clip(r / max(1.0, self.island_radius), 0, 1)
        bottom = top - np.maximum(2, np.floor(thick * (1 - frac * frac))).astype(np.int64)
        H = self.height
        ys = np.arange(H).reshape(H, 1, 1)
        inside = (r <= self.island_radius).reshape(1, 16, 16)
        blocks[:] = self.AIR
        blocks[inside & (ys <= top.reshape(1, 16, 16)) & (ys > bottom.reshape(1, 16, 16))] = self.END_STONE
        x0, z0 = cx * 16, cz * 16
        # spikes and cages
        for pil in self.pillars:
            R = pil["radius"]
            if pil["x"] + R + 2 < x0 or pil["x"] - R - 2 > x0 + 15 or pil["z"] + R + 2 < z0 or pil["z"] - R - 2 > z0 + 15:
                continue
            for z in range(16):
                for x in range(16):
                    dx, dz = x + x0 - pil["x"], z + z0 - pil["z"]
                    if dx * dx + dz * dz <= R * R + R:
                        blocks[40 : pil["top"] + 1, z, x] = self.OBSIDIAN
                    if pil["caged"] and max(abs(dx), abs(dz)) <= 2:
                        top_y = pil["top"]
                        edge = max(abs(dx), abs(dz)) == 2
                        for y in range(top_y + 1, top_y + 4):
                            if edge and y < H:
                                blocks[y, z, x] = self.BARS
                        if top_y + 4 < H:
                            blocks[top_y + 4, z, x] = self.BARS
        # fountain: bedrock floor disc, rim ring and centre pillar
        fx, fy, fz = self.fountain
        rim = float(self.p["fountain"]["rim_radius"])
        for z in range(16):
            for x in range(16):
                dx, dz = x + x0 - fx, z + z0 - fz
                d = math.hypot(dx, dz)
                if d <= rim + 0.5:
                    blocks[fy - 1, z, x] = self.BEDROCK
                    blocks[fy : fy + 4, z, x] = self.AIR
                    if d > rim - 0.5:
                        blocks[fy, z, x] = self.BEDROCK
                    if dx == 0 and dz == 0:
                        blocks[fy : fy + 4, z, x] = self.BEDROCK
        self._arrival(blocks, x0, z0)

    def _arrival(self, blocks: np.ndarray, x0: int, z0: int) -> None:
        px, py, pz = self.platform
        if px + 16 < x0 or px - 16 > x0 + 15 or pz + 16 < z0 or pz - 16 > z0 + 15:
            return
        kind = self.arrival.get("kind", "open")
        depth = int(self.arrival.get("depth", 0))
        H = self.height
        for z in range(16):
            for x in range(16):
                wx, wz = x + x0, z + z0
                dx, dz = wx - px, wz - pz
                if kind in ("buried_shallow", "buried_deep") and dx * dx + dz * dz <= 81:
                    blocks[py : min(H, py + 4 + depth), z, x] = self.END_STONE
                if kind == "overhang" and -4 <= dx <= 6 and abs(dz) <= 6:
                    blocks[py + 4 : py + 6, z, x] = self.END_STONE
                if kind == "open" and dx * dx + dz * dz <= 64:
                    blocks[py, z, x] = self.END_STONE
                    blocks[py + 1 : min(H, py + 8), z, x] = self.AIR
                if abs(dx) <= 2 and abs(dz) <= 2:
                    blocks[py, z, x] = self.OBSIDIAN
                    blocks[py + 1 : py + 4, z, x] = self.AIR
