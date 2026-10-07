"""Offline reads of a practice world's saved region files: blocks and biomes at given positions.

Used to audit spawn anchors in a world that must not be driven (``rsg.live.anchors audit --offline``):
nothing here talks to the game. The region files are what the game last saved (autosave every
5 minutes, or a ``/save-all``), so a block changed since then is not seen yet.

Format (Java 1.16.1 Anvil): a region file holds 32 x 32 chunks; a chunk's ``Level.Sections`` hold
16 x 16 x 16 blocks as a palette plus ``BlockStates`` (since 1.16 an index never spans two longs);
``Level.Biomes`` holds 1024 biome ids, one per 4 x 4 x 4 cell (y 0-255).

Privileged evidence only (practice worlds; never an agent input).
"""

from __future__ import annotations

import io
import math
import zlib
import gzip
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

import nbtlib
import numpy as np

SECTOR = 4096
REGION = 32

# Java 1.16.1 numeric biome ids (Level.Biomes) -> names.
BIOMES: dict[int, str] = {
    0: "ocean", 1: "plains", 2: "desert", 3: "mountains", 4: "forest", 5: "taiga", 6: "swamp", 7: "river",
    8: "nether_wastes", 9: "the_end", 10: "frozen_ocean", 11: "frozen_river", 12: "snowy_tundra", 13: "snowy_mountains",
    14: "mushroom_fields", 15: "mushroom_field_shore", 16: "beach", 17: "desert_hills", 18: "wooded_hills", 19: "taiga_hills",
    20: "mountain_edge", 21: "jungle", 22: "jungle_hills", 23: "jungle_edge", 24: "deep_ocean", 25: "stone_shore",
    26: "snowy_beach", 27: "birch_forest", 28: "birch_forest_hills", 29: "dark_forest", 30: "snowy_taiga",
    31: "snowy_taiga_hills", 32: "giant_tree_taiga", 33: "giant_tree_taiga_hills", 34: "wooded_mountains", 35: "savanna",
    36: "savanna_plateau", 37: "badlands", 38: "wooded_badlands_plateau", 39: "badlands_plateau", 40: "small_end_islands",
    41: "end_midlands", 42: "end_highlands", 43: "end_barrens", 44: "warm_ocean", 45: "lukewarm_ocean", 46: "cold_ocean",
    47: "deep_warm_ocean", 48: "deep_lukewarm_ocean", 49: "deep_cold_ocean", 50: "deep_frozen_ocean", 127: "the_void",
    129: "sunflower_plains", 130: "desert_lakes", 131: "gravelly_mountains", 132: "flower_forest", 133: "taiga_mountains",
    134: "swamp_hills", 140: "ice_spikes", 149: "modified_jungle", 151: "modified_jungle_edge", 155: "tall_birch_forest",
    156: "tall_birch_hills", 157: "dark_forest_hills", 158: "snowy_taiga_mountains", 160: "giant_spruce_taiga",
    161: "giant_spruce_taiga_hills", 162: "modified_gravelly_mountains", 163: "shattered_savanna",
    164: "shattered_savanna_plateau", 165: "eroded_badlands", 166: "modified_wooded_badlands_plateau",
    167: "modified_badlands_plateau", 168: "bamboo_jungle", 169: "bamboo_jungle_hills", 170: "soul_sand_valley",
    171: "crimson_forest", 172: "warped_forest", 173: "basalt_deltas",
}


class WorldFileError(RuntimeError):
    pass


def region_dir(game_dir: Path | str, world: str = "New World") -> Path:
    return Path(game_dir) / "saves" / world / "region"


def read_chunk_nbt(region_root: Path, cx: int, cz: int) -> Any | None:
    """The chunk's NBT (nbtlib), or None when the chunk was never saved."""
    path = region_root / f"r.{cx >> 5}.{cz >> 5}.mca"
    if not path.is_file():
        return None
    idx = (cx & 31) + (cz & 31) * REGION
    with path.open("rb") as f:
        f.seek(idx * 4)
        entry = f.read(4)
        if len(entry) < 4:
            return None
        offset, sectors = int.from_bytes(entry[:3], "big"), entry[3]
        if offset == 0 or sectors == 0:
            return None
        f.seek(offset * SECTOR)
        head = f.read(5)
        if len(head) < 5:
            raise WorldFileError(f"{path}: chunk {cx},{cz} points past the end of the file")
        length, ctype = int.from_bytes(head[:4], "big"), head[4]
        payload = f.read(length - 1)
    if ctype == 2:
        raw = zlib.decompress(payload)
    elif ctype == 1:
        raw = gzip.decompress(payload)
    elif ctype == 3:
        raw = payload
    else:
        raise WorldFileError(f"{path}: chunk {cx},{cz} has compression {ctype}")
    return nbtlib.File.parse(io.BytesIO(raw))


def unpack_states(longs: Any, palette_len: int) -> np.ndarray:
    """4096 palette indices from a 1.16 ``BlockStates`` long array (no index spans two longs)."""
    bits = max(4, int(math.ceil(math.log2(max(2, palette_len)))))
    per = 64 // bits
    arr = np.asarray(longs, dtype=np.int64).view(np.uint64)
    mask = np.uint64((1 << bits) - 1)
    shifts = (np.arange(per, dtype=np.uint64) * np.uint64(bits))[None, :]
    vals = (arr[:, None] >> shifts) & mask
    return vals.reshape(-1)[:4096].astype(np.int32)


def _block_name(entry: Any) -> tuple[str, dict[str, str]]:
    name = str(entry["Name"])
    props = {str(k): str(v) for k, v in (entry.get("Properties") or {}).items()}
    return name, props


@dataclass
class _Chunk:
    status: str
    sections: dict[int, tuple[list[tuple[str, dict[str, str]]], np.ndarray]]
    biomes: np.ndarray | None


@dataclass
class WorldReader:
    """Cached block / biome reads from one world's region files."""

    game_dir: Path
    world: str = "New World"
    _cache: dict[tuple[int, int], _Chunk | None] = field(default_factory=dict)

    @property
    def root(self) -> Path:
        return region_dir(self.game_dir, self.world)

    def chunk(self, cx: int, cz: int) -> _Chunk | None:
        key = (cx, cz)
        if key not in self._cache:
            nbt = read_chunk_nbt(self.root, cx, cz)
            if nbt is None:
                self._cache[key] = None
            else:
                level = nbt["Level"]
                secs: dict[int, tuple[list[tuple[str, dict[str, str]]], np.ndarray]] = {}
                for s in level.get("Sections") or []:
                    pal = s.get("Palette")
                    states = s.get("BlockStates")
                    if pal is None or states is None:
                        continue
                    palette = [_block_name(e) for e in pal]
                    secs[int(s["Y"])] = (palette, unpack_states(states, len(palette)))
                bio = level.get("Biomes")
                self._cache[key] = _Chunk(str(level.get("Status", "")), secs, np.asarray(bio, dtype=np.int32) if bio is not None and len(bio) == 1024 else None)
        return self._cache[key]

    def saved(self, x: int, z: int) -> bool:
        """The chunk holding column (x, z) is saved as a full (decorated) chunk."""
        c = self.chunk(x >> 4, z >> 4)
        return c is not None and c.status == "full"

    def block(self, x: int, y: int, z: int) -> tuple[str, dict[str, str]] | None:
        """``(id, properties)``; ``minecraft:air`` for an empty section; None when the chunk is not saved."""
        c = self.chunk(x >> 4, z >> 4)
        if c is None:
            return None
        sec = c.sections.get(y >> 4)
        if sec is None:
            return ("minecraft:air", {})
        palette, idx = sec
        i = int(idx[((y & 15) << 8) | ((z & 15) << 4) | (x & 15)])
        return palette[i] if 0 <= i < len(palette) else ("minecraft:air", {})

    def biome(self, x: int, y: int, z: int) -> str | None:
        c = self.chunk(x >> 4, z >> 4)
        if c is None or c.biomes is None:
            return None
        i = ((max(0, min(255, y)) >> 2) << 4) | (((z & 15) >> 2) << 2) | ((x & 15) >> 2)
        bid = int(c.biomes[i])
        return BIOMES.get(bid, f"biome#{bid}")

    def surface_y(self, x: int, z: int, *, top: int = 255, skip: Iterable[str] = ()) -> int | None:
        """The y of the highest non-air block in column (x, z) (``skip`` ids count as air)."""
        sk = set(skip)
        for y in range(top, -1, -1):
            b = self.block(x, y, z)
            if b is None:
                return None
            if b[0] not in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air") and b[0] not in sk:
                return y
        return None

    def find(self, lo: tuple[int, int, int], hi: tuple[int, int, int], ids: set[str]) -> Iterator[tuple[tuple[int, int, int], str]]:
        """Every block in the inclusive box whose id is in ``ids`` (vectorised per section).
        Unsaved chunks are skipped (see :meth:`missing_chunks`)."""
        x0, y0, z0 = (min(a, b) for a, b in zip(lo, hi))
        x1, y1, z1 = (max(a, b) for a, b in zip(lo, hi))
        y0, y1 = max(0, y0), min(255, y1)
        for cx in range(x0 >> 4, (x1 >> 4) + 1):
            for cz in range(z0 >> 4, (z1 >> 4) + 1):
                c = self.chunk(cx, cz)
                if c is None:
                    continue
                for sy, (palette, idx) in c.sections.items():
                    if sy < (y0 >> 4) or sy > (y1 >> 4):
                        continue
                    want = [i for i, (n, _) in enumerate(palette) if n in ids]
                    if not want:
                        continue
                    hits = np.nonzero(np.isin(idx, want))[0]
                    for h in hits:
                        h = int(h)
                        x, y, z = (cx << 4) | (h & 15), (sy << 4) | (h >> 8), (cz << 4) | ((h >> 4) & 15)
                        if x0 <= x <= x1 and y0 <= y <= y1 and z0 <= z <= z1:
                            yield (x, y, z), palette[int(idx[h])][0]

    def missing_chunks(self, lo: tuple[int, int, int], hi: tuple[int, int, int]) -> int:
        n = 0
        for cx in range(min(lo[0], hi[0]) >> 4, (max(lo[0], hi[0]) >> 4) + 1):
            for cz in range(min(lo[2], hi[2]) >> 4, (max(lo[2], hi[2]) >> 4) + 1):
                c = self.chunk(cx, cz)
                if c is None or c.status != "full":
                    n += 1
        return n


__all__ = ["BIOMES", "WorldFileError", "WorldReader", "read_chunk_nbt", "region_dir", "unpack_states"]
